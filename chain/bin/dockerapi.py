# minimal Docker Engine API client over unix socket (no docker-cli in alpine)
import http.client, json, socket, urllib.parse
class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(120)
        self.sock.connect("/var/run/docker.sock")
def api(method, path, body=None):
    c = UnixHTTP("localhost")
    data = json.dumps(body).encode() if body is not None else None
    c.request(method, path, body=data, headers={"Content-Type": "application/json"})
    r = c.getresponse(); raw = r.read(); c.close()
    return r.status, raw
def run_container(image, cmd, entrypoint=None, binds=None, env=None, workdir=None, network=None):
    cfg = {"Image": image, "Cmd": cmd, "AttachStdout": True, "AttachStderr": True,
           "HostConfig": {"Binds": binds or [], "AutoRemove": False}}
    if entrypoint: cfg["Entrypoint"] = entrypoint
    if env: cfg["Env"] = env
    if workdir: cfg["WorkingDir"] = workdir
    if network: cfg["HostConfig"]["NetworkMode"] = network
    st, raw = api("POST", "/containers/create", cfg)
    if st not in (200, 201):
        raise RuntimeError(f"create {st} {raw[:200]!r}")
    cid = json.loads(raw)["Id"]
    try:
        st, raw = api("POST", f"/containers/{cid}/start")
        if st not in (204, 304):
            raise RuntimeError(f"start {st} {raw[:200]!r}")
        st, raw = api("POST", f"/containers/{cid}/wait")
        code = json.loads(raw).get("StatusCode", -1) if raw else -1
        st, raw = api("GET", f"/containers/{cid}/logs?stdout=1&stderr=1")
        # strip 8-byte stream headers
        out, i = b"", 0
        while i + 8 <= len(raw):
            n = int.from_bytes(raw[i+4:i+8], "big"); out += raw[i+8:i+8+n]; i += 8 + n
        return code, out or raw
    finally:
        api("DELETE", f"/containers/{cid}?force=1")
