"""A public channel bucket for the reader tests: records and requests as a publisher wrote them."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread

from hermes_cli.release_channels import (
    build_prefix, canonical_json, channel_key, package_versions, validate_record, validate_request,
)

REPOSITORY = "example/hermes-agent"


@contextmanager
def object_server():
    """Serve ``objects`` (key -> bytes) at ``<url>/bucket/<key>``; yields ``(url, objects)``."""
    objects: dict[str, bytes] = {}
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            with lock:
                body = objects.get(self.path.removeprefix("/bucket/"))
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", objects
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def preview_identity(name: str, token: str) -> dict:
    pascal = f"HermesChannel{token}"
    return {"token": token, "displayName": f"Hermes {name}",
            "appId": f"ai.hermes.channel.h{token}", "appNamePascal": pascal,
            "artifactNamePascal": pascal, "cliName": f"hermes-{name}",
            "windowsExecutableName": pascal, "msixAppIdWithOrg": f"NousResearch.{pascal}"}


def create(objects: dict, name: str, token: str) -> dict:
    """An active preview channel with no head."""
    record = validate_record({"schema": 1, "name": name, "repository": REPOSITORY,
                              "policy": "preview", "state": "active", "revision": 1,
                              "nextSequence": 1, "head": None, "identity": preview_identity(name, token)})
    objects[channel_key(name)] = canonical_json(record)
    return record


def allocate(objects: dict, url: str, record: dict, build_id: str, commit: str, source_version: str) -> dict:
    """The build request for the channel's next sequence, stored beside the advanced record."""
    sequence = record["nextSequence"]
    version, windows_version = package_versions(sequence)
    request = {"schema": 1, "buildId": build_id, "channel": record["name"], "sequence": sequence,
               "repository": REPOSITORY, "commit": commit, "sourceVersion": source_version,
               "version": version, "windowsVersion": windows_version,
               "identity": deepcopy(record["identity"]), "bundleEnv": {}, "publicBase": url + "/bucket"}
    validate_request(request, repository=REPOSITORY, base_url=url + "/bucket")
    record.update(revision=record["revision"] + 1, nextSequence=sequence + 1,
                  lastAllocation={"buildId": build_id, "sequence": sequence})
    objects[channel_key(record["name"])] = canonical_json(record)
    objects[build_prefix(build_id) + "request.json"] = canonical_json(request)
    return request
