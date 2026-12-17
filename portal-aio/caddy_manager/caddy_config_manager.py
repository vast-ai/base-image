import hashlib
import hmac
import os
import re
import secrets
import stat
import tempfile
import yaml
import subprocess
import time
import shortuuid

CADDY_BIN = "/opt/portal-aio/caddy_manager/caddy"
# The Instance Portal FastAPI (localhost:11111). Its provisioner control route
# (/capabilities/provision) is served on localhost only; Caddy refuses it on the
# public edge.
PORTAL_INTERNAL_PORT = 11111
CADDY_CONFIG = "/etc/Caddyfile"
CERT_PATH = "/etc/instance.crt"
KEY_PATH = "/etc/instance.key"
MAX_RETRIES = 5

# ADR 0077: the sign-in cookie holds a random key of its own, made once per container,
# never the instance token. Everything that carries a credential (the key, the token
# matchers, the password hash) is written to AUTH_SNIPPETS_FILE, root-only, which the
# Caddyfile imports. The Caddyfile itself stays readable: non-root programs read it
# (Selkies checks it for `tls` to choose its transport).
KEY_DIR = "/etc/vast-portal"
COOKIE_KEY_FILE = "cookie-key"
# ADR 0078: Caddy sends the portal this key, made once per container, on the routes it
# forwards to the portal; the portal accepts a request from outside the container only
# when it carries the key. The header that sends it is in AUTH_SNIPPETS_FILE.
EDGE_KEY_FILE = "edge-key"
EDGE_HEADER = "X-Vast-Portal-Edge"
AUTH_SNIPPETS_FILE = os.path.join(KEY_DIR, "auth.caddy")
# ADR 0074: a password generated here is recorded root-only for the log redactors
# (portal/redact.py reads this path) and shown on the console only.
GENERATED_PASSWORD_DIR = "/run/vast-portal"
GENERATED_PASSWORD_FILE = os.path.join(GENERATED_PASSWORD_DIR, "generated-password")
_KEY_RE = re.compile(r"[0-9a-f]{64}")


def _write_private(path, text):
    """Write a root-only file under KEY_DIR, replacing it whole."""
    os.makedirs(KEY_DIR, mode=0o700, exist_ok=True)
    os.chmod(KEY_DIR, 0o700)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _binding(key, bound_to):
    return hmac.new(key.encode(), bound_to.encode(), hashlib.sha256).hexdigest()


def read_instance_key(name, label, bound_to=None):
    """The stored key, or None when there is none, it belongs to another label, or
    (when bound_to is given) it was made for other credentials. The file is the label,
    the key and a keyed hash of the credentials, one per line; the portal reads only
    the first two."""
    try:
        with open(os.path.join(KEY_DIR, name)) as f:
            saved_label, key, saved_binding = (f.read().split("\n") + ["", "", ""])[:3]
    except OSError:
        return None
    if saved_label != (label or "") or not _KEY_RE.fullmatch(key):
        return None
    if bound_to is not None and not hmac.compare_digest(saved_binding, _binding(key, bound_to)):
        return None
    return key


def instance_key(name, label, bound_to=""):
    """Return the key stored under KEY_DIR/<name>, making a new one when there is
    none, it is malformed, or it was made for another container label or other
    credentials. Tying the key to the label means a snapshot or a committed image never
    carries a working key into another instance; tying it to the credentials means
    changing the web password signs every browser out
    (ADR 0077)."""
    key = read_instance_key(name, label, bound_to)
    if key:
        return key
    key = secrets.token_hex(32)
    _write_private(os.path.join(KEY_DIR, name), f"{label or ''}\n{key}\n{_binding(key, bound_to)}\n")
    return key


def load_config(yaml_path='/etc/portal.yaml'):
    if os.path.exists(yaml_path):
        # A present-but-unusable cache must be treated as ABSENT — fall through and
        # regenerate from PORTAL_CONFIG rather than crashing Caddy's whole startup.
        # Three ways it gets that way: caddy.sh `touch`es the file before any
        # PORTAL_CONFIG exists (`yaml.safe_load('')` is None); the doc parses but has
        # no usable applications map; or the file is truncated/corrupt — this function
        # writes it non-atomically below, so a container killed mid-write leaves
        # exactly that. Say so in the log: silently discarding an operator's file is
        # how "my portal.yaml edit vanished" becomes an unanswerable question.
        try:
            with open(yaml_path, 'r') as file:
                data = yaml.safe_load(file)
        except (OSError, yaml.YAMLError, UnicodeDecodeError) as e:
            print(f"Ignoring unusable {yaml_path} ({type(e).__name__}: {e}); "
                  f"regenerating from PORTAL_CONFIG")
            data = None
        # Require a NON-EMPTY mapping. The isinstance check matters because a list
        # reaches generate_caddyfile() and dies on .items(); the non-empty check
        # matters because an empty map makes Caddy generate a Caddyfile with no front
        # ports at all — verified on a live instance, where port 1111 disappeared and
        # the box lost every external route in, with nothing to restore it. Treating
        # empty as "regenerate from PORTAL_CONFIG" keeps that self-healing.
        if isinstance(data, dict) and isinstance(data.get('applications'), dict) \
                and data['applications']:
            return data['applications']
        if data is not None:
            print(f"Ignoring {yaml_path}: no usable 'applications' map; "
                  f"regenerating from PORTAL_CONFIG")

    apps_string = os.environ.get('PORTAL_CONFIG', '')
    if not apps_string:
        raise ValueError("No configuration found in YAML or environment variable")
    
    apps = {}
    for app_string in apps_string.split('|'):
        hostname, ext_port, int_port, path, name = app_string.split(':', 4)
        
        apps[name] = {
            'hostname': hostname,
            'external_port': int(ext_port),
            'internal_port': int(int_port),
            'open_path': str(path),
            'name': name
        }
    
    # Persisting the cache is best-effort: we already have a usable config in hand, so
    # a read-only /etc or an unwritable file must not stop Caddy from starting. (The
    # same condition that makes the file unreadable above usually makes it unwritable.)
    # ATOMICALLY. `open(path,"w")` truncates immediately and the content only
    # lands at close, so this file spent ~0.5ms (90ms under CPU throttling)
    # existing and empty on every write. Six services key their entire startup
    # decision on it: exit_portal.sh waits for the file to EXIST and then greps
    # it for their name, so a reader landing in that window sees no match,
    # self-skips with `sleep 6; exit 0`, and — because conf.d carries
    # autorestart=unexpected + exitcodes=0 — is never restarted. The service is
    # gone for the life of the instance and the portal HIDES it, because a skip
    # marker means "not configured" rather than "failed".
    #
    # tempfile + os.replace, the pattern provisioner/manifest.py already uses for
    # exactly this reason: a reader sees either the old file or the new one.
    yaml_data = {"applications": apps}
    try:
        # Resolve first: open(path,"w") wrote THROUGH a symlink, os.replace
        # unlinks it and leaves a regular file. Nothing in-repo symlinks this,
        # but exit_portal.sh and five provisioning scripts all resolve it with
        # `realpath -q`, which is only meaningful if someone expected to. Also
        # keeps the temp file on the target's own filesystem.
        yaml_path = os.path.realpath(yaml_path)
        yaml_dir = os.path.dirname(yaml_path) or "."
        fd, tmp = tempfile.mkstemp(dir=yaml_dir, suffix=".yaml")
        try:
            # mkstemp creates 0600 and ignores umask, and os.replace publishes
            # THAT inode — so without this the restrictive mode travels with the
            # rename and /etc/portal.yaml becomes root-only. syncthing.conf is
            # the one base unit that drops privileges (`user=user`), so its grep
            # here would get EACCES, `! grep` would be true, and it would take
            # the self-skip path — `sleep 6; exit 0`, terminal under
            # autorestart=unexpected — logging "not in /etc/portal.yaml" while
            # Syncthing is plainly in PORTAL_CONFIG. That is the exact misleading
            # skip this change exists to remove, reintroduced by the fix for it.
            #
            # Worse than it sounds: /etc is on the persisted overlay and the OLD
            # code path preserves an existing file's mode, so an instance that
            # booted once on a bad image would keep 0600 even after an image
            # rollback. Match what open(path,"w") produced under umask 022.
            try:
                # Keep an operator's own chmod if they set one; otherwise match
                # what open(path,"w") produced under the image's umask 022.
                mode = stat.S_IMODE(os.stat(yaml_path).st_mode)
            except OSError:
                mode = 0o644
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w") as file:
                yaml.dump(yaml_data, file, default_flow_style=False, sort_keys=False)
            os.replace(tmp, yaml_path)
        except BaseException:
            # Never leave the temp file behind, and never leave a HALF file at
            # the real path — os.replace is the only thing that publishes.
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        print(f"Could not write {yaml_path} ({type(e).__name__}: {e}); "
              f"continuing with the config from PORTAL_CONFIG")

    return apps


# The cert-usability predicate shared with 55-tls-cert-gen.sh (which decides
# whether to REGENERATE) and base/27-caddy-tls.sh (which asserts on the result).
# Exit codes: 0 usable, 3 matched-but-expired, 1 unusable. See its own header for
# why the three hand-rolled copies this replaced were each wrong, and why expiry
# is a separate code rather than a boolean.
#
# 3, not 2: bash's own exit status for a syntax error is 2, so a truncated or
# half-written helper exits 2 — and reading 2 as "expired, serve anyway" would
# serve TLS over whatever is on disk, the fail-open ADR 0026 exists to close. We
# only serve on 3 AND only when stderr carries the helper's own "has expired"
# sentinel (below), so a stray 3 without it fails closed too.
CERT_USABLE = "/opt/instance-tools/bin/cert-usable"
CERT_EXPIRED = 3
CERT_EXPIRED_SENTINEL = "has expired"


def _validate_without_helper():
    """The predicate, in-process, for when the helper is not on disk.

    NOT a fourth answer to the question — deliberately the same comparison the
    helper makes (PEM SubjectPublicKeyInfo of each side, no hashing step in
    which an empty result can stop looking empty), minus the expiry check, which
    this caller tolerates anyway.

    It exists because the portal does NOT ship only by `COPY`. release-portal.yml
    publishes `portal-aio` as a tarball and first_boot/10-update-instance-portal.sh
    untars it over /opt/portal-aio on any version mismatch — so a portal release
    lands on already-published derivatives and on customer images built FROM
    older vast bases, none of which have /opt/instance-tools/bin/cert-usable.
    Failing closed there would disable HTTPS on instances whose certificate is
    perfectly fine: an OLDER image is not a BROKEN one, and this is the one place
    that distinction has to be made in code rather than in an ADR.
    """
    def spki(*args):
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return ""
        return r.stdout if r.returncode == 0 else ""

    cert_pub = spki("openssl", "x509", "-in", CERT_PATH, "-noout", "-pubkey")
    key_pub = spki("openssl", "pkey", "-in", KEY_PATH, "-pubout")
    return bool(cert_pub) and cert_pub == key_pub


def validate_cert_and_key():
    """Is the instance certificate good enough for Caddy to serve TLS with?

    "Good enough" is not the same question 55-tls-cert-gen.sh asks. An EXPIRED
    but matched pair is a regenerate at boot and a SERVE here, because the only
    fallback available to this function is no TLS at all — the same public port
    in plaintext, carrying the portal auth token in ?token=. An expired
    certificate still encrypts. Nothing repairs certificates outside a boot, so
    treating expiry as fatal would silently downgrade any long-lived instance
    whose cert lapsed the moment supervisor restarted caddy.

    The previous version validated the key with the RSA-ONLY `openssl rsa` entry
    point and its `-check` flag. A valid EC key cannot be loaded by it at all, so
    an operator-supplied EC pair failed here, wait_for_valid_certs() spent
    MAX_RETRIES x 5s on it, and HTTPS was then disabled on a certificate that was
    completely fine. It also never compared the cert to the key, so a mismatched
    pair was accepted and Caddy served a listener nothing could complete a
    handshake with.
    """
    try:
        proc = subprocess.run(
            [CERT_USABLE, CERT_PATH, KEY_PATH],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, timeout=15, text=True,
        )
    except OSError:
        # The population this branch exists for: an OLDER base image that predates
        # /opt/instance-tools/bin/cert-usable but took a newer portal tarball
        # (release-portal.yml publishes portal-aio, first_boot untars it over an
        # older image). Say so — Caddy logs only to stdout, there is no on-instance
        # log file, and on the exact fleet where the fallback runs an operator
        # otherwise sees only "Files are present but invalid" with no hint that the
        # helper was even absent.
        print("cert-usable helper is absent (older base image); validating with "
              "the in-process SPKI comparison instead.")
        return _validate_without_helper()
    except subprocess.SubprocessError as e:
        print(f"cert-usable helper did not complete ({type(e).__name__}); "
              "validating with the in-process SPKI comparison instead.")
        return _validate_without_helper()

    rc = proc.returncode
    # Serve on expiry ONLY when the helper says so explicitly: exit 3 AND its own
    # "has expired" sentinel on stderr. A syntactically broken helper exits 2 (or
    # some other code) with no sentinel and falls through to `rc == 0` — fail
    # closed — rather than being read as expired.
    if rc == CERT_EXPIRED and CERT_EXPIRED_SENTINEL in (proc.stderr or ""):
        # "when certificate generation is enabled": the two states that produce
        # an expired-and-kept pair are generate_tls_cert not true and a missing
        # helper — in both, a bare "restart to fix" would be false advice.
        print("Instance certificate has EXPIRED but still matches its key; "
              "serving TLS with it rather than falling back to plaintext. "
              "Restarting the instance regenerates it when certificate "
              "generation (generate_tls_cert) is enabled.")
        return True
    return rc == 0


def wait_for_valid_certs():
    attempts = 0
    while attempts < MAX_RETRIES:
        if os.path.exists(CERT_PATH) and os.path.exists(KEY_PATH):
            if validate_cert_and_key():
                print("Certificate and key are present and valid.")
                return True
            else:
                print(f"Files are present but invalid, attempt {attempts + 1} of {MAX_RETRIES}.")
        else:
            print(f"Waiting for certificate and key to be present, attempt {attempts + 1} of {MAX_RETRIES}.")
        attempts += 1
        time.sleep(5)
    return False


def is_port_auth_excluded(external_port):
    excluded_ports = set()
    for port in os.getenv('AUTH_EXCLUDE', '').split(','):
        try:
            excluded_ports.add(int(port.strip()))
        except ValueError:
            pass  # an entry that is not a port excludes nothing
    return external_port in excluded_ports


def caddy_serves(app):
    """Whether Caddy has a site for this entry: a proxied port the platform maps."""
    return (app['external_port'] != app['internal_port']
            and bool(os.environ.get(f"VAST_TCP_PORT_{app['external_port']}")))


def site_signs_in(app, enable_auth):
    """Whether this entry's site asks for sign-in. The one rule for the site blocks and
    for whether the Basic login snippet exists: a site importing a snippet that was
    not written would stop Caddy loading at all."""
    return enable_auth and caddy_serves(app) and not is_port_auth_excluded(app['external_port'])


def generate_caddyfile(config):
    if os.environ.get('ENABLE_HTTPS', 'false').lower() != 'true' or not wait_for_valid_certs():
        enable_https = False
    else:
        enable_https = True

    enable_auth = True if os.environ.get('ENABLE_AUTH', 'true').lower() != 'false' else False
    web_username = os.environ.get('WEB_USERNAME', 'vastai')
    
    # Dual token support - both WEB_PASSWORD and OPEN_BUTTON_TOKEN can work simultaneously
    web_password = os.environ.get('WEB_PASSWORD')
    open_button_token = os.environ.get('OPEN_BUTTON_TOKEN')
    
    if not web_password and not open_button_token:
        web_password = shortuuid.uuid()
        open_button_token = web_password
    elif not web_password:
        web_password = open_button_token
    elif not open_button_token:
        open_button_token = web_password
    
    # Strip characters that are unsafe in cookie values / CEL strings.
    # Done early so every downstream use (CEL matchers, Set-Cookie headers,
    # basic_auth hash, console output) sees the same sanitized value.
    def _sanitize_token(s):
        return s.replace('\r', '').replace('\n', '').replace(';', '')

    web_password = _sanitize_token(web_password)
    open_button_token = _sanitize_token(open_button_token)

    caddy_identifier = os.environ.get('VAST_CONTAINERLABEL')

    # Configurable options
    enable_compression = os.environ.get('CADDY_ENABLE_COMPRESSION', 'true').lower() == 'true'
    # Caddy's admin API listens on 127.0.0.1:2019 by DEFAULT, unauthenticated, and it
    # accepts POST /stop. Nothing in portal-aio uses it — there is no `caddy reload`
    # anywhere, config changes land by restarting the supervisor unit — so it is pure
    # surface. Measured 2026-09-10: Pinokio, which bundles its own caddy, polled
    # GET /config/ for three minutes and then POSTed /stop; caddy exited 0 and supervisor
    # did NOT restart it, because `autorestart=unexpected` + `exitcodes=0` treats a clean
    # exit as expected. That policy is right — it is what lets exit_serverless.sh stop
    # units in serverless mode — which is exactly why the admin socket must not be able to
    # trigger it. Any process in the container could take the portal's front door down.
    #
    # CADDY_ENABLE_ADMIN=true restores it without a rebuild, for anyone who genuinely
    # wants to drive caddy over its API.
    enable_admin = os.environ.get('CADDY_ENABLE_ADMIN', 'false').lower() == 'true'
    flush_interval = os.environ.get('CADDY_FLUSH_INTERVAL', '-1')  # -1 = immediate (good for SSE)

    if enable_https:
        servers_block = 'servers {\n    listener_wrappers {\n        http_redirect\n        tls\n    }\n}'
    else:
        servers_block = ''

    admin_block = '' if enable_admin else 'admin off'

    # Escape a value for a CEL string literal that sits inside a backtick Caddyfile
    # token. The Caddyfile has no escapes inside backticks (a backtick ends the
    # token) and Caddy rewrites {name} as a placeholder even inside a CEL string, so
    # those characters, the CEL quote and backslash, and control characters become
    # CEL hex escapes. Everything else stays literal, so a log line that quotes the
    # expression still shows the plain value for the redactors to find.
    def cel_escape(s):
        return ''.join(f'\\x{ord(ch):02x}' if ch in '\\"`{}' or ord(ch) < 0x20 or ord(ch) == 0x7f else ch
                       for ch in s.replace('\r', '').replace('\n', ''))

    # ADR 0077: the cookie carries this key, never the instance token or the web
    # password. Hex only, so it needs no escaping anywhere it is written.
    cookie_key = instance_key(COOKIE_KEY_FILE, caddy_identifier,
                              "\0".join((web_username, web_password, open_button_token)))

    # Build token matchers - always use CEL expressions for safety.
    # Simple query/header_regexp matchers break with regex-special chars in passwords (e.g. * + .)
    passwords = [cel_escape(web_password)]
    if open_button_token != web_password:
        passwords.append(cel_escape(open_button_token))
    # ?token= also takes the cookie key: a tunnel link carries it, because a tunnel is
    # its own site and the cookie set on the instance's address is not sent to it.
    token_cel = " || ".join(f'{{http.request.uri.query.token}} == "{v}"' for v in passwords + [cookie_key])
    cookie_cel = f'{{http.request.header.Cookie}}.contains("{caddy_identifier}_auth_token={cookie_key}")'
    bearer_cel = " || ".join(f'{{http.request.header.Authorization}} == "Bearer {v}"' for v in passwords)

    # A valid ?token= request is treated as an interactive browser navigation
    # when it asks for HTML (sent on both http and https) or carries a top-level
    # fetch marker (secure-context only). The Open Button probe is axios
    # (Accept: application/json, text/plain, */* — no text/html, no Sec-Fetch),
    # so it never matches here and falls through to the cookie-less token route,
    # which serves content directly instead of relying on a redirect + cookie.
    browser_nav_cel = '{http.request.header.Accept}.contains("text/html") || {http.request.header.Sec-Fetch-Dest} == "document"'

    token_auth_matcher = f'''(token_auth_matcher) {{
        @token_auth {{
            expression `{token_cel}`
        }}
    }}'''
    token_auth_browser_matcher = f'''(token_auth_browser_matcher) {{
        @token_auth_browser {{
            expression `({token_cel}) && ({browser_nav_cel})`
        }}
    }}'''
    cookie_matcher = f'''(has_valid_auth_cookie_matcher) {{
        @has_valid_auth_cookie {{
            expression `{cookie_cel}`
        }}
    }}'''
    bearer_matcher = f'''(has_valid_bearer_token_matcher) {{
        @has_valid_bearer_token {{
            expression `{bearer_cel}`
        }}
    }}'''

    # ADR 0075: a request riding on a credential the browser adds by itself (the
    # cookie, a cached Basic login) passes only from the instance's own page, unless
    # it is a plain read. The expression says when a request is ALLOWED, so one that
    # fails to evaluate never lets a request through (Caddy answers 500).
    same_origin_cel = same_origin_expression(cors_allowed_origins(), cel_escape)
    same_origin_matcher = f'''(same_origin_matcher) {{
        @same_origin {{
            expression `{same_origin_cel}`
        }}
    }}'''

    # Compression snippet
    compression_snippet = '''
    (compression) {
        encode zstd gzip
    }
    ''' if enable_compression else ''

    needs_auth = any(site_signs_in(a, enable_auth) for a in config.values())
    edge_key = instance_key(EDGE_KEY_FILE, caddy_identifier)
    auth_snippets = generate_auth_snippets(
        [token_auth_matcher, token_auth_browser_matcher, cookie_matcher, bearer_matcher],
        caddy_identifier, cookie_key, web_username, web_password, needs_auth)
    auth_snippets += f'''
(portal_edge_key) {{
        header_up {EDGE_HEADER} "{edge_key}"
    }}
'''

    caddyfile = fr'''
    {{
        {admin_block}
        {servers_block}
    }}

    import {AUTH_SNIPPETS_FILE}

    (noauth_matcher) {{
        @noauth {{
            expression `{{http.request.header.Authorization}} == ""`
            path /.well-known/change-password
            path /manifest.json
            path /manifest.webmanifest
            path /site.webmanifest
            path /.well-known/security.txt
            path /security.txt
        }}
    }}

    (real_ip_map) {{
        map {{http.request.header.cf-connecting-ip}} {{real_ip}} {{
            ""     {{remote_host}}
            default {{http.request.header.cf-connecting-ip}}
        }}
    }}

    (forwarded_protocol_map) {{
        map {{http.request.header.cf-visitor}} {{forwarded_protocol}} {{
            ""     {{scheme}}
            default https
        }}
    }}

    {same_origin_matcher}

    (origin_refused) {{
        header X-Vast-Refused origin
        header Cache-Control no-store
        respond "{ORIGIN_REFUSED_BODY}" 403
    }}
    {compression_snippet}
    '''

    for app_name, app_config in config.items():
        external_port = app_config['external_port']
        internal_port = app_config['internal_port']
        hostname = app_config['hostname']

        if not caddy_serves(app_config):
            continue

        caddyfile += f":{external_port} {{\n"
        if enable_https:
            caddyfile += f'    tls {CERT_PATH} {KEY_PATH}\n'
        
        if enable_compression:
            caddyfile += '    import compression\n'
        
        caddyfile += '    root * /opt/portal-aio/caddy_manager/public\n\n'
        caddyfile += '    ' + get_not_ready_handler_block() + '\n\n'

        if internal_port == PORTAL_INTERNAL_PORT:
            # Exec-capable control routes are localhost-only: refuse them on the
            # public edge before any auth/proxy route. localhost:11111 (in-container,
            # not via Caddy) still serves them, so the in-container provisioner,
            # on-box agents and the boot path are unaffected.
            caddyfile += get_control_route_deny_block()

        if site_signs_in(app_config, enable_auth):
            caddyfile += generate_auth_config(hostname, internal_port, flush_interval)
        else:
            caddyfile += generate_noauth_config(hostname, internal_port, flush_interval)
                                                               
        caddyfile += "}\n\n"

    return caddyfile, auth_snippets, web_username, web_password, open_button_token


def generate_auth_snippets(matchers, caddy_identifier, cookie_key, username, password, needs_auth):
    """The snippets that hold a credential, for AUTH_SNIPPETS_FILE (ADR 0077).

    The Caddyfile imports this file and uses the snippets by name, so nothing in the
    Caddyfile itself can sign anyone in. The password hash is only made when a site
    signs in (it runs `caddy hash-password`)."""
    snippets = list(matchers)
    snippets.append(f'''(set_auth_cookie) {{
        header Set-Cookie "{caddy_identifier}_auth_token={cookie_key}; Path=/; Max-Age=604800; HttpOnly; SameSite=lax"
    }}''')
    if needs_auth:
        # On stdin: an argument would be readable by every process in the container.
        done = subprocess.run([CADDY_BIN, 'hash-password'], input=password + "\n",
                              capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError(f"caddy hash-password failed ({done.returncode})")
        hashed = done.stdout.strip().splitlines()[-1]
        snippets.append(f'''(basic_login) {{
        basic_auth {{
            {username} "{hashed}"
        }}
    }}''')
    return "\n\n".join(snippets) + "\n"

def get_control_route_deny_block():
    """Refuse the provisioner control route on the public edge.

    Covers `/capabilities/provision` (install+exec-as-root) only. The supervisor
    process controls (`/supervisor/process/<name>/<start|stop|restart>`) are
    deliberately NOT matched: the Instance Portal is reached over the public edge,
    never on localhost, so the Services UI drives start/stop/restart remotely —
    denying them here would make service management permanently unusable. They stay
    token-gated like the rest of the portal. Read-only `/supervisor/processes` and
    `/capabilities/services` are likewise not matched.

    Emitted as a `handle` (not a `route`): the Caddyfile adapter sorts the
    `handle` directive BEFORE `route`, so a `route`-based deny loses to the
    catch-all `handle` that `generate_noauth_config()` emits (ENABLE_AUTH=false
    or the portal port in AUTH_EXCLUDE) and never fires. A matched `handle`
    joins the same handle mutual-exclusion group as that catch-all and, being
    first and matched, wins in BOTH the authed and noauth configs. localhost:11111
    (in-container, not via Caddy) is never affected.
    """
    return '''    @vast_control_routes path /capabilities/provision /capabilities/provision/*
    handle @vast_control_routes {
        respond "This control route is available on localhost only" 403
    }

'''


def get_not_ready_handler_block():
    """Placeholder shown while the backing service is still starting up.

    A CDN tunnel in front of the instance (Cloudflare) replaces an origin 5xx
    *body* with its own "Host is down" page, so a 502 loader never reaches a
    tunnelled user. We therefore serve the loader as HTTP 200 **only for requests
    that arrive over a Cloudflare tunnel** (they carry a ``Cf-Ray`` header); every
    other path — direct port access, Vast's own proxy, an uptime probe — keeps the
    real 502, so nothing that reads the status as a machine-readable "not ready"
    signal is misled (ADR 0017, option B).

    The ``X-Portal-Placeholder`` marker is emitted on both paths; 502.html's poll
    reloads only when that marker is absent *and* the status is not a 5xx (i.e. the
    backend is answering for real). Request matchers do not discriminate inside ``handle_errors`` on this
    Caddy build, so the CF decision is made at site scope via a request var and
    read back as the ``status`` placeholder. The matcher covers 502 (connection
    refused), 503 (no upstream) and 504 (bound but not answering yet, e.g. during
    model load); a backend's own 5xx *response* is passed through untouched, not
    swallowed here. The proxy blocks strip any upstream ``X-Portal-Placeholder`` so
    only Caddy can set it.
    """
    return '''@cf_tunnel header Cf-Ray *
    vars not_ready_status 502
    vars @cf_tunnel not_ready_status 200

    handle_errors 502 503 504 {
        rewrite * /502.html
        header X-Portal-Placeholder true
        header Cache-Control "no-store"
        file_server {
            status {vars.not_ready_status}
        }
    }'''

ORIGIN_REFUSED_BODY = "Refused by the instance portal: this request came from another site's page."

# A plain read: page loads, links and images arrive with or without an Origin from
# many legitimate places (the Open button among them), so they are not checked. A
# WebSocket is a GET with an Upgrade header, and over HTTP/2 a CONNECT, so neither
# counts as a read.
_READ_METHODS = '["GET", "HEAD", "OPTIONS"]'


def cors_allowed_origins():
    """The origins listed in CADDY_CORS_ALLOWED_ORIGINS, comma-separated."""
    raw = os.environ.get("CADDY_CORS_ALLOWED_ORIGINS", "")
    # "null" is the origin of every sandboxed frame and data: page, so it would let any
    # of them through; it is never a real site to allow.
    return [o.strip() for o in raw.split(",") if o.strip() and o.strip() != "null"]


def same_origin_expression(allowed_origins, cel_escape):
    """CEL for the @same_origin matcher (ADR 0075).

    True when the request may pass on the cookie or a cached Basic login:
      - no Origin (a script, curl, the readiness check);
      - Origin equal to the origin it arrived on: the browser's scheme (from
        Cf-Visitor through a tunnel, via the forwarded_protocol map), "://", and
        the Host as received, port included. The match runs before the proxy step,
        so CADDY_HEADER_UP_LOCALHOST's rewrite has not happened yet;
      - Origin listed in CADDY_CORS_ALLOWED_ORIGINS;
      - a read: GET, HEAD or OPTIONS with no Upgrade header.
    A '*' in the list turns the rule off for the instance.
    """
    if "*" in allowed_origins:
        return "true"
    parts = [
        '{http.request.header.Origin} == ""',
        '{http.request.header.Origin} == {forwarded_protocol} + "://" + {http.request.hostport}',
    ]
    if allowed_origins:
        listed = ", ".join(f'"{cel_escape(o)}"' for o in allowed_origins)
        parts.append(f"{{http.request.header.Origin}} in [{listed}]")
    parts.append(f'({{http.request.method}} in {_READ_METHODS} && {{http.request.header.Upgrade}} == "")')
    return " || ".join(parts)


def get_cors_block():
    """
    Generate a CORS header block for Caddy.
    The behavior is controlled via environment variables:
      - CADDY_CORS_ALLOWED_ORIGINS: comma-separated list or single origin string.
        If unset or empty, no CORS headers are added.
      - CADDY_CORS_ALLOWED_METHODS: methods for Access-Control-Allow-Methods.
        Defaults to "GET, POST, PUT, DELETE, OPTIONS" if not set.
      - CADDY_CORS_ALLOWED_HEADERS: headers for Access-Control-Allow-Headers.
        Defaults to "Authorization, Content-Type" if not set.
    Does not override headers sent by backend services
    """
    allowed_origins = os.environ.get("CADDY_CORS_ALLOWED_ORIGINS", "").strip()
    if not allowed_origins:
        # Do not expose permissive CORS by default; require explicit configuration.
        return ""
    allowed_methods = os.environ.get(
        "CADDY_CORS_ALLOWED_METHODS",
        "GET, POST, PUT, DELETE, OPTIONS",
    ).strip()
    allowed_headers = os.environ.get(
        "CADDY_CORS_ALLOWED_HEADERS",
        "Authorization, Content-Type",
    ).strip()
    return f'''header ?Access-Control-Allow-Origin "{allowed_origins}"
            header ?Access-Control-Allow-Methods "{allowed_methods}"
            header ?Access-Control-Allow-Headers "{allowed_headers}"'''

def is_host_passthrough(internal_port):
    # CADDY_HOST_PASSTHROUGH lists internal ports whose app checks Origin against Host
    # itself (Selkies). Caddy then forwards the browser's Host unchanged so that check
    # keeps working; there is deliberately no "true" form (ADR 0050).
    passthrough = os.environ.get('CADDY_HOST_PASSTHROUGH', '')
    return str(internal_port) in [p.strip() for p in passthrough.split(',') if p.strip()]


def get_reverse_proxy_block(hostname, internal_port, flush_interval):
    use_localhost = False
    header_up_localhost = os.environ.get('CADDY_HEADER_UP_LOCALHOST', '')
    if header_up_localhost:
        ports_list = [p.strip() for p in header_up_localhost.split(',')]
        use_localhost = header_up_localhost.lower() == "true" or str(internal_port) in ports_list

    if is_host_passthrough(internal_port):
        # Wins over the localhost rewrite, which also rewrites Origin and would
        # defeat the app's own same-origin check.
        host_header = ""
    elif use_localhost:
        host_header = f'''
            header_up Host localhost:{internal_port}
            header_up Origin {{forwarded_protocol}}://localhost:{internal_port}
        '''
    else:
        host_header = f"header_up Host {{upstream_hostport}}"
    
    # Set, not added: a value sent by the client is replaced (ADR 0078).
    edge_header = "import portal_edge_key" if internal_port == PORTAL_INTERNAL_PORT else ""

    return f'''reverse_proxy {hostname}:{internal_port} {{
            {host_header}
            {edge_header}
            header_up X-Forwarded-Proto {{forwarded_protocol}}
            header_up X-Real-IP {{real_ip}}
            header_down -X-Portal-Placeholder
            flush_interval {flush_interval}
        }}'''


def generate_noauth_config(hostname, internal_port, flush_interval):
    return f'''
    import real_ip_map
    import forwarded_protocol_map

    route /portal-resolver {{
        header Access-Control-Allow-Origin "*"
        header Access-Control-Allow-Methods "GET, OPTIONS"
        header Access-Control-Allow-Headers "*"
        respond 200
    }}

    handle {{
        {get_reverse_proxy_block(hostname, internal_port, flush_interval)}
    }}
    '''


def generate_auth_config(hostname, internal_port, flush_interval):
    cors_block = get_cors_block()
    proxy_block = get_reverse_proxy_block(hostname, internal_port, flush_interval)

    return f'''
    import noauth_matcher
    import real_ip_map
    import forwarded_protocol_map

    route /portal-resolver {{
        header Access-Control-Allow-Origin "*"
        header Access-Control-Allow-Methods "GET, OPTIONS"
        header Access-Control-Allow-Headers "*"
        respond 200
    }}

    import token_auth_browser_matcher
    import token_auth_matcher
    import has_valid_auth_cookie_matcher
    import has_valid_bearer_token_matcher
    import same_origin_matcher

    route @token_auth_browser {{
        import set_auth_cookie
        uri query -token
        redir * {{uri}} 302
    }}

    route @token_auth {{
        import set_auth_cookie
        uri query -token
        handle {{
            {cors_block}
            {proxy_block}
        }}
    }}

    # Bearer before the cookie: a page cannot send it without already holding the
    # token, so it is not subject to the origin rule (ADR 0075).
    route @has_valid_bearer_token {{
        handle {{
            {cors_block}
            {proxy_block}
        }}
    }}

    # The cookie and Basic are added by the browser itself, so they pass only from
    # the instance's own page or as a plain read (ADR 0075). Everything here is a
    # `route`, which keeps its written order: the refusal runs only when the nested
    # route did not match.
    route @has_valid_auth_cookie {{
        route @same_origin {{
            handle {{
                {cors_block}
                {proxy_block}
            }}
        }}
        import origin_refused
    }}

    route {{
        # ADR 0078: browsers fetch some well-known files without credentials. Caddy
        # answers those itself, with no sign-in challenge, and never passes them on;
        # a signed-in request for the same path reaches the app as any other does.
        respond @noauth 404
        import basic_login
        route @same_origin {{
            import set_auth_cookie
            handle {{
                {cors_block}
                {proxy_block}
            }}
        }}
        import origin_refused
    }}
'''


def banner_lines(username, generated):
    """The login banner. It names where each credential is, never its value (ADR 0074)."""
    lines = ["*****", "*", "* Automatic login is enabled via the 'Open' button"]
    if generated:
        lines += ["* Neither WEB_PASSWORD nor OPEN_BUTTON_TOKEN is set, so a password was",
                  "* generated for this start. It is shown on the console only."]
    else:
        lines += [f"* Web login: user '{username}', password $WEB_PASSWORD if set, else $OPEN_BUTTON_TOKEN",
                  "* API requests: Authorization: Bearer $OPEN_BUTTON_TOKEN (or $WEB_PASSWORD)"]
    return lines + ["*", "*****"]


def _record_generated_password(value):
    os.makedirs(GENERATED_PASSWORD_DIR, mode=0o700, exist_ok=True)
    os.chmod(GENERATED_PASSWORD_DIR, 0o700)
    tmp = GENERATED_PASSWORD_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    os.replace(tmp, GENERATED_PASSWORD_FILE)


def _to_console(line):
    """Write a line to the container's console only, past log-tee, so it is in no log
    file. logging.sh keeps the console open as VAST_CONSOLE_FD. On an image whose
    logging.sh does not, the line is printed and the portal's readers redact it."""
    fd = os.environ.get("VAST_CONSOLE_FD", "")
    if fd.isdigit():
        try:
            os.write(int(fd), (line + "\n").encode())
            return
        except OSError:
            pass
    print(line)


def main():
    # Before /etc/portal.yaml is published: Caddy and Syncthing both wait for it (ADR 0061).
    # Never allowed to stop config generation.
    try:
        import mptcp_off
        mptcp_off.apply()
    except Exception as e:
        print(f"mptcp_off: skip: {e}")

    try:
        config = load_config()
        caddyfile_content, auth_snippets, username, password, open_token = generate_caddyfile(config)

        # Credentials first and root-only; the Caddyfile that imports them stays
        # readable and carries none (ADR 0077).
        _write_private(AUTH_SNIPPETS_FILE, auth_snippets)
        with open(CADDY_CONFIG, 'w') as f:
            f.write(caddyfile_content)

        subprocess.run([CADDY_BIN, 'fmt', '--overwrite', CADDY_CONFIG])

        if "*" in cors_allowed_origins():
            print("* CADDY_CORS_ALLOWED_ORIGINS contains '*': the same-origin check for "
                  "WebSockets and state-changing requests is off (ADR 0075)")

        generated = password if not (os.environ.get('WEB_PASSWORD') or os.environ.get('OPEN_BUTTON_TOKEN')) else None
        if generated:
            # Recorded before anything is printed, so the redactors already know it.
            _record_generated_password(generated)
        for line in banner_lines(username, generated is not None):
            print(line)
        if generated:
            _to_console(f"* Generated web login for this start: {username} / {generated}")

    except Exception as e:
        print(f"Error: {e}")


if __name__ == "__main__":
    main()