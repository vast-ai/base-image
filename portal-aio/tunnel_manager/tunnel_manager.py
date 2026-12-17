import os
import re
import requests
import asyncio
import json
import yaml
from datetime import datetime, timedelta
from typing import Dict, Optional
from fastapi import FastAPI, HTTPException
import aiohttp
from urllib.parse import urlparse
from cachetools import TTLCache
import ipaddress
import logging
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "portal"))
from access_check import AccessCheck  # noqa: E402

cloudflare_metrics = os.environ.get("CLOUDFLARE_METRICS", "localhost:11113")
public_ipaddr = None
app = FastAPI()
# ADR 0078: the portal is the tunnel manager's only caller, and it calls directly.
app.add_middleware(AccessCheck, allow_caddy=False)


CLOUDFLARED_BIN = "/opt/portal-aio/tunnel_manager/cloudflared"

# The quick-tunnel URL cloudflared prints on startup. A module constant, not an
# inline literal, so the contract test asserts against the SAME pattern the code
# uses — a copy in the test would keep passing after this one drifted. cloudflared
# is fetched unpinned at build time (releases/latest), so its output format is a
# third-party contract that can move under us; test_cloudflared_contract.py is
# what turns that from a silent breakage into a red build.
QUICK_TUNNEL_URL_RE = re.compile(r'(https://\w+(-\w+){1,}\.trycloudflare\.com)')
CF_TUNNEL_TOKEN = os.environ.get('CF_TUNNEL_TOKEN')
cloudflared_account_process: Optional[asyncio.subprocess.Process] = None

def get_scheme():
    if os.environ.get("ENABLE_HTTPS", "false").lower() != "true":
        scheme = "http"
    else:
        scheme = "https"
    return scheme

def load_config():
    yaml_path = '/etc/portal.yaml'
    if os.path.exists(yaml_path):
        with open(yaml_path, 'r') as file:
            data = yaml.safe_load(file) or {}
            config_applications = data.get('applications', {})
            return hydrate_applications(config_applications)
    return {}

def hydrate_applications(applications):
    # External ports that Caddy actually proxies — an entry whose internal port
    # differs from its external port. For these, Caddy owns the listener and its
    # scheme follows ENABLE_HTTPS.
    proxied_external_ports = {
        app["external_port"]
        for app in applications.values()
        if app["external_port"] != app["internal_port"]
    }
    for app_name, app in applications.items():
        # A straight-through :8080 entry (external == internal == 8080) is served
        # over TLS directly by Vast launch-mode Jupyter — BUT only when nothing
        # else is proxying :8080. In supervisor mode :8080 is the proxied Jupyter
        # entry (8080->18080) plus a :8080->:8080 frontend alias for the terminal;
        # there Caddy owns the listener, so the alias must follow ENABLE_HTTPS too,
        # otherwise its target_url would point https at an http listener (and
        # split into a second, broken tunnel). Detecting the proxy entry lets us
        # tell the two modes apart from the config shape alone, which also covers
        # the --jupyter-override case (proxied :8080 even though /.launch exists).
        if (
            app["external_port"] == app["internal_port"]
            and app["internal_port"] == 8080
            and 8080 not in proxied_external_ports
        ):
            scheme = "https"
        else:
            scheme = get_scheme()
        applications[app_name]["target_url"] = f'{scheme}://{app["hostname"]}:{app["external_port"]}'
    return applications

def get_scheme_for_external_port(port: int) -> str:
    """Scheme actually served on a given external port.

    Derived from the hydrated portal config so it stays consistent with the
    tunnel target_urls (and with hydrate_applications' launch-mode handling):
    a straight-through :8080 entry is direct TLS only when nothing else proxies
    :8080 (launch-mode Jupyter); in supervisor mode Caddy owns the listener and
    the scheme follows ENABLE_HTTPS. Falls back to get_scheme() for ports that
    aren't in the portal config.
    """
    for app in load_config().values():
        if app["external_port"] == port:
            return urlparse(app["target_url"]).scheme
    return get_scheme()

# Function to fetch the public IP address
def get_public_ip():
    # We should have this from the first request after clicking the Open button - Use the less reliable $PUBLIC_IPADDR otherwise
    if public_ipaddr is not None:
        return public_ipaddr
    else:
        return os.environ.get('PUBLIC_IPADDR')

@app.put("/set-public-ip/{ip}")
def set_external_ip(ip: str):
    try:
        # Try to create an IPv4 address object, which will raise a ValueError if invalid
        ip_obj = ipaddress.IPv4Address(ip)
        
        # If valid, set the global ip_address
        global public_ipaddr
        public_ipaddr = str(ip_obj)
        
        # Return status 200 if successful
        return {"status": "success", "ip": public_ipaddr}

    except ValueError:
        # Return status 500 if invalid IP address
        raise HTTPException(status_code=500, detail="Invalid IPv4 address")


@app.get("/get-direct-url/{port}")
def get_port_mapping(port: int):
    # Fetch the public IP
    public_ip = get_public_ip()

    # Match the scheme Caddy/the service actually serves on this external port
    # rather than hard-coding https for :8080 (which is only correct in
    # launch mode, not when Caddy serves :8080 over http in supervisor mode).
    scheme = get_scheme_for_external_port(port)

    # Fetch the environment variable dynamically
    env_var_name = f"VAST_TCP_PORT_{port}"
    port_value = os.getenv(env_var_name)

    if port_value is None:
        raise HTTPException(status_code=404, detail=f"Environment variable {env_var_name} not found")

    # Return the {PUBLIC_IP}:{PORT_VALUE}
    return {"result": f"{scheme}://{public_ip}:{port_value}"}

class QuickTunnel:
    def __init__(self, target_url: str):
        self.target = self.get_parsed_target(target_url)
        self.protocol = self.target.scheme
        self.hostname = self.target.hostname
        self.port = self.target.port
        self.process: Optional[asyncio.subprocess.Process] = None
        self.tunnel_url: Optional[str] = None
        self._print_task = None

    def get_parsed_target(self, target_url: str):
        """Parse and normalize target URL."""
        if not target_url.startswith(('http://', 'https://')):
            target_url = 'http://' + target_url
        
        return urlparse(target_url)

    async def start(self, timeout: int = 30):
        """Start the cloudflared process and capture the tunnel URL."""
        try:
            self.process = await asyncio.create_subprocess_exec(
                # --no-autoupdate: cloudflared otherwise replaces its own binary
                # in a running customer instance, unreviewed, and restarts itself
                # to do it — which under supervisord reads as churn and makes a
                # genuine failure harder to see. The version that ships is decided
                # at build time and validated by the contract test; it must not
                # change underneath a running instance.
                CLOUDFLARED_BIN, '--no-autoupdate', '--no-tls-verify',
                '--url', self.target.geturl(),
                env = os.environ.copy(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT
            )
            
            # Create a task for getting the tunnel URL
            async def wait_for_tunnel_url():
                while True:
                    if not self.process or self.process.stdout is None:
                        raise Exception("Process or stdout is None")
                        
                    line = await self.process.stdout.readline()
                    if not line:
                        raise Exception("Process stopped without providing tunnel URL")
                        
                    line_str = line.decode().strip()
                    print(f"[{self.target.geturl()}] {line_str}")
                    # Avoid error response URLS on the trycloudflare domain
                    match = QUICK_TUNNEL_URL_RE.search(line_str)
                    if match:
                        self.tunnel_url = match.group(1)
                        return self.tunnel_url

            # Wait for URL with timeout
            try:
                await asyncio.wait_for(wait_for_tunnel_url(), timeout)
            except asyncio.TimeoutError:
                await self.stop()
                raise TimeoutError(f"Tunnel didn't start within {timeout} seconds")

            if not self.tunnel_url:
                raise Exception("Failed to start tunnel")
            
            self._print_task = asyncio.create_task(self._print_output())
            
        except Exception as e:
            await self.stop()
            raise Exception(f"Failed to start tunnel: {str(e)}")

    async def _print_output(self):
        """Continuously print the process output."""
        while True:
            try:
                if not self.process or self.process.stdout is None:
                    break
                    
                line = await self.process.stdout.readline()
                if not line:
                    break
                    
                print(f"[{self.target.geturl()}] {line.decode().strip()}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"Error reading output for {self.target.geturl()}: {e}")
                break

    async def stop(self):
        """Stop the tunnel and printing."""
        if self._print_task:
            self._print_task.cancel()
            try:
                await self._print_task
            except asyncio.CancelledError:
                pass
                
        if self.process:
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=5)
            except asyncio.TimeoutError:
                self.process.kill()  # Force kill if it doesn't terminate
                await self.process.wait()

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop()

quick_tunnels: Dict[str, QuickTunnel] = {}

async def monitor_processes():
    """Ensure tunnels stopped outside of this process are handled"""
    while True:
        for key, tunnel in list(quick_tunnels.items()):
            if tunnel.process.returncode is not None:
                print(f"Process for {key} has died. Removing from dictionary.")
                del quick_tunnels[key]
        await asyncio.sleep(10)  # Check every 10 seconds

class CloudflareDaemon:
    def __init__(self, token: str):
        self.token = token
        self.metrics = f"{cloudflare_metrics}"
        self.process: Optional[asyncio.subprocess.Process] = None
        self._print_task = None

    async def start(self, timeout: int = 30):
        """Start the cloudflared process and wait for startup confirmation."""
        try:
            async def start_process():
                self.process = await asyncio.create_subprocess_exec(
                    CLOUDFLARED_BIN, '--no-autoupdate', 'tunnel',
                    '--metrics', self.metrics,
                    'run', '--token', self.token,
                    env = os.environ.copy(),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT
                )
                
                # Wait for first line of output to confirm startup
                if self.process.stdout:
                    first_line = await self.process.stdout.readline()
                    if not first_line:
                        raise Exception("Process stopped immediately after startup")
                    print(f"Cloudflare daemon started: {first_line.decode().strip()}")

            # Wait for process to start with timeout
            try:
                await asyncio.wait_for(start_process(), timeout)
            except asyncio.TimeoutError:
                await self.stop()
                raise TimeoutError(f"Daemon didn't start within {timeout} seconds")

            self._print_task = asyncio.create_task(self._print_output())
            
        except Exception as e:
            await self.stop()
            raise Exception(f"Failed to start cloudflared daemon: {str(e)}")

    async def _print_output(self):
        """Continuously print the process output."""
        while True:
            try:
                if not self.process or self.process.stdout is None:
                    break
                line = await self.process.stdout.readline()
                if not line:
                    break
                print(f"[cloudflared] {line.decode().strip()}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"Error reading output: {e}")
                break

    async def stop(self):
        """Stop the tunnel and printing."""
        if self._print_task:
            self._print_task.cancel()
            try:
                await self._print_task
            except asyncio.CancelledError:
                pass
        if self.process:
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=5)
            except asyncio.TimeoutError:
                self.process.kill()  # Force kill if it doesn't terminate
                await self.process.wait()

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop()


# The Instance Portal's control API listens only on 127.0.0.1:PORTAL_INTERNAL_PORT.
# A quick tunnel is a user-driven cloudflared process that exposes a local target
# to the public internet; pointed at the portal's own control port it would put
# the exec-capable control routes on a public URL. The AUTHORITATIVE defence is in
# the portal app itself (portal/control_access.require_local_caller): it refuses
# those routes for any request that arrived through a proxy, so a tunnelled request
# is rejected regardless of what hostname was used to reach loopback.
#
# This check is only a cheap EARLY refusal of the obvious case, so we don't spawn
# cloudflared and flash a public URL for a plainly-local target. It is deliberately
# a literal-spelling match and is NOT relied on for completeness: a hostname that
# resolves to loopback by DNS (e.g. *.nip.io), an IPv4-mapped IPv6 literal, or a
# trailing-dot FQDN will pass this check and still be refused by the app-side guard.
# Do not treat this function as the security boundary.
PORTAL_INTERNAL_PORT = 11111


def _targets_portal_control_api(target_url: str) -> bool:
    """True if target_url is an obvious literal spelling of the loopback control
    port. Early-exit optimisation only — see the module comment above; the
    authoritative control is portal/control_access.require_local_caller."""
    try:
        parsed = urlparse(
            target_url
            if target_url.startswith(("http://", "https://"))
            else "http://" + target_url
        )
        port = parsed.port
    except ValueError:
        return False
    if port != PORTAL_INTERNAL_PORT:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in ("", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


async def create_quick_tunnel(target_url: str) -> QuickTunnel:
    tunnel = QuickTunnel(target_url)
    await tunnel.start()
    return tunnel


async def get_or_create_quick_tunnel(target_url: str) -> QuickTunnel:
    if _targets_portal_control_api(target_url):
        raise HTTPException(
            status_code=403,
            detail=(
                "Refusing to tunnel the Instance Portal control API "
                f"(127.0.0.1:{PORTAL_INTERNAL_PORT}); its control routes are "
                "localhost-only."
            ),
        )
    if target_url in quick_tunnels:
        return quick_tunnels[target_url]

    tunnel = await create_quick_tunnel(target_url)
    quick_tunnels[target_url] = tunnel
    return tunnel

async def get_existing_quick_tunnel(target_url: str) -> QuickTunnel:
    if target_url in quick_tunnels:
        return quick_tunnels[target_url]
    else:
        return None

async def get_named_tunnel_url(port: int) -> str:
    config_url = f"http://{cloudflare_metrics}/config"
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(config_url, timeout=10) as response:
                if response.status != 200:
                    raise HTTPException(status_code=404, detail="Tunnel config not found")
                
                content = await response.text()
                
                try:
                    metrics = json.loads(content)
                except json.JSONDecodeError as e:
                    raise Exception("Failed to parse config as JSON")

        ingress = metrics.get('config', {}).get('ingress', [])
        
        for entry in ingress:
            service = entry.get('service', '')
            if isinstance(service, str) and service.startswith("http") and service.endswith(f":{port}"):
                hostname = entry.get('hostname')
                if hostname:
                    return f"https://{hostname}"
                
        raise HTTPException(status_code=404, detail="Named tunnel not found")
    
    except HTTPException as e:
        # Re-raise the HTTPException without modifying it
        raise e
    except asyncio.TimeoutError:
        raise Exception("Timeout while connecting to cloudflared metrics endpoint")
    except aiohttp.ClientError as e:
        raise Exception(f"Connection error: {str(e)}")
    except Exception as e:
        raise

@app.get("/get-named-tunnels")
async def get_named_tunnels():
    config_url = f"http://{cloudflare_metrics}/config"
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(config_url, timeout=10) as response:
                if response.status != 200:
                    raise HTTPException(status_code=404, detail="Tunnel config not found")
                
                content = await response.text()
                metrics = json.loads(content)

        ingress = metrics.get('config', {}).get('ingress', [])
        named_tunnels = []
        
        for entry in ingress:
            service = entry.get('service', '')
            hostname = entry.get('hostname')
            if isinstance(service, str) and service.startswith("http") and hostname:
                named_tunnels.append({
                    "targetUrl": service,
                    "tunnelUrl": f"https://{hostname}"
                })
                
        return named_tunnels

    except HTTPException as e:
        # Re-raise the HTTPException without modifying it
        raise e
    except aiohttp.ClientConnectorError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/get-quick-tunnel/{target_url:path}")
async def get_quick_tunnel(target_url: str):
    try:
        tunnel = await get_or_create_quick_tunnel(target_url)
        return {"tunnel_url": tunnel.tunnel_url}
    except HTTPException:
        # Preserve the deny (403) and any other explicit status unchanged.
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/get-quick-tunnel-if-exists/{target_url:path}")
async def get_quick_tunnel_if_exists(target_url: str):
    try:
        tunnel = await get_existing_quick_tunnel(target_url)
        if tunnel:
            return {"tunnel_url": tunnel.tunnel_url}
        else:
            raise HTTPException(status_code=404, detail="Quick tunnel not found")
    except HTTPException as e:
        # Re-raise the HTTPException without modifying it
        raise e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    
@app.get("/get-all-quick-tunnels")
async def get_all_quick_tunnels():
    active_tunnels = []
    for target_url, tunnel in quick_tunnels.items():
        if tunnel.tunnel_url:
            active_tunnels.append({
                "targetUrl": target_url,
                "tunnelUrl": tunnel.tunnel_url
            })
    return active_tunnels

@app.post("/stop-quick-tunnel/{target_url:path}")
async def stop_quick_tunnel(target_url: str):
    if target_url not in quick_tunnels:
        raise HTTPException(status_code=404, detail="Quick tunnel not found")
    
    tunnel = quick_tunnels[target_url]
    await tunnel.stop()

    del quick_tunnels[target_url]
    return {"message": "Quick tunnel stopped successfully"}

@app.post("/refresh-quick-tunnel/{target_url:path}")
async def refresh_quick_tunnel(target_url: str):
    if target_url in quick_tunnels:
        await stop_quick_tunnel(target_url)
    tunnel = await get_or_create_quick_tunnel(target_url)
    return {"tunnel_url": tunnel.tunnel_url}

@app.get("/get-named-tunnel/{port:int}")
async def get_named_tunnel(port: int):
    if not CF_TUNNEL_TOKEN:
        raise HTTPException(status_code=404, detail="CF_TUNNEL_TOKEN is not set")
    try:
        tunnel_url = await get_named_tunnel_url(port)
        return {"tunnel_url": tunnel_url}
    
    except HTTPException as e:
        # Re-raise the HTTPException without modifying it
        raise e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

async def _create_default_tunnels():
    """Create quick tunnels for all configured apps.

    Runs as a background task so the API server is available immediately
    (otherwise /get-direct-url etc. return 500 while tunnels are being
    created).
    """
    try:
        config = load_config()

        # Only one tunnel per external port. Several portal entries can share
        # an external port: supervisor-managed Jupyter exposes :8080 for the
        # app proxied from :18080 plus a :8080->:8080 entry that exists purely
        # as a frontend alias (the terminal). Caddy collapses these into a
        # single :8080 listener, so a second tunnel for the same external port
        # is redundant. hydrate_applications already gives both entries the same
        # scheme (so they share a target_url), but gating on the external port
        # guarantees a single tunnel regardless of any future scheme divergence.
        # Prefer the proxied entry (internal_port != external_port) so the
        # surviving tunnel's scheme matches what Caddy actually serves.
        selected = {}  # external_port -> app_name
        for app_name, app_config in config.items():
            ext = app_config['external_port']
            prev = selected.get(ext)
            if prev is None or (
                config[prev]['internal_port'] == ext
                and app_config['internal_port'] != ext
            ):
                selected[ext] = app_name

        unique_targets = {}  # target_url -> app_name
        for app_name in selected.values():
            unique_targets[config[app_name]['target_url']] = app_name

        # Create tunnels sequentially with a small delay between each
        # to avoid hitting Cloudflare's rate limiter on quick tunnel
        # creation.  Failed tunnels are retried with longer back-off.
        failed_targets = []
        for i, target_url in enumerate(unique_targets):
            app_name = unique_targets[target_url]
            if i > 0:
                await asyncio.sleep(2)
            try:
                tunnel = await get_or_create_quick_tunnel(target_url)
                print(f"Default Tunnel started for {app_name} ({target_url}) - {tunnel.tunnel_url}")
            except Exception as e:
                print(f"Failed to create default tunnel for {app_name} ({target_url}): {e}")
                failed_targets.append(target_url)

        # Retry failed tunnels with increasing back-off
        for target_url in failed_targets:
            app_name = unique_targets[target_url]
            for attempt in range(1, 4):
                delay = attempt * 10
                print(f"Retrying tunnel for {app_name} ({target_url}) in {delay}s (attempt {attempt}/3)")
                await asyncio.sleep(delay)
                try:
                    tunnel = await get_or_create_quick_tunnel(target_url)
                    print(f"Default Tunnel started for {app_name} ({target_url}) - {tunnel.tunnel_url}")
                    break
                except Exception as e:
                    print(f"Retry {attempt}/3 failed for {app_name} ({target_url}): {e}")
    except Exception as e:
        print(f"Error creating default tunnels: {e}")


@app.on_event("startup")
async def startup_event():
    # Suppress uvicorn access logs after uvicorn has configured its loggers.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    try:
        # Monitor quick tunnels in case user kills them
        asyncio.create_task(monitor_processes())

        # Create the main cloudflared process to handle named tunnels
        global cloudflared_account_process
        if CF_TUNNEL_TOKEN:
            try:
                cloudflared_account_process = CloudflareDaemon(CF_TUNNEL_TOKEN)
                await cloudflared_account_process.start()
                print("Named tunnel process started")
            except Exception as e:
                print(f"Failed to start named tunnel process: {str(e)}")

        # Create default tunnels in the background so the API server
        # starts accepting requests immediately (e.g. /get-direct-url).
        asyncio.create_task(_create_default_tunnels())
    except Exception as e:
        print(f"Startup failed: {str(e)}")
        raise

@app.on_event("shutdown")
async def shutdown_event():
    for tunnel in quick_tunnels.values():
        await tunnel.stop()

    if cloudflared_account_process:
        await cloudflared_account_process.stop()
        print("Full tunnel process terminated")

    await asyncio.gather(*[tunnel.process.wait() for tunnel in quick_tunnels.values() if tunnel.process])
    if cloudflared_account_process:
        await cloudflared_account_process.wait()