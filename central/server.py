"""HTTP API for the central control plane.

Run:
  python3 -m central.server --db central/central.db --port 8090 \
      --signing-key "$CENTRAL_SIGNING_KEY"

Authentication is a LAN-scope header contract: X-User and X-Role
(operator | reviewer | qa | administrator). §9 RBAC maps to scoped permissions.
Production deployments front this with the site identity provider and TLS.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import validation, verification
from .errors import CentralError, NotFoundError
from .service import CentralService

ROLE_PERMISSIONS = {
    "operator": {"read"},
    "reviewer": {"read", "audit_read"},
    "qa": {"read", "audit_read", "esign"},
    "administrator": {"read", "audit_read", "esign", "admin"},
}


class CentralHandler(BaseHTTPRequestHandler):
    service: CentralService
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # keep test output quiet
        return

    # -- helpers --------------------------------------------------------
    def _send(self, status: int, payload, content_type: str = "application/json; charset=utf-8") -> None:
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(body)

    def _json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > 10 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CentralError(f"invalid JSON body: {exc}", 400) from exc
        if not isinstance(body, dict):
            raise CentralError("request body must be a JSON object", 400)
        return body

    def _identity(self, require: bool = True) -> tuple[str, str, set[str]]:
        user = (self.headers.get("X-User") or "").strip()
        role = (self.headers.get("X-Role") or "").strip().lower()
        if not user or role not in ROLE_PERMISSIONS:
            if require:
                raise CentralError(
                    "unauthorized: require X-User and X-Role (operator|reviewer|qa|administrator)", 401)
            return "", "", set()
        return user, role, ROLE_PERMISSIONS[role]

    @staticmethod
    def _require(permissions: set[str], permission: str) -> None:
        if permission not in permissions:
            raise CentralError(f"forbidden: role lacks permission '{permission}'", 403)

    @staticmethod
    def _signer_check(body: dict, user: str) -> tuple[str, str]:
        signer = str(body.get("signer") or user).strip()
        if signer != user:
            raise CentralError("signer must match X-User", 403)
        meaning = str(body.get("meaning") or "").strip()
        if not meaning:
            raise CentralError("meaning is required for an e-signed action", 400)
        return signer, meaning

    # -- dispatch -------------------------------------------------------
    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def _handle(self, method: str) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
            service = self.service

            if path == "/health" and method == "GET":
                self._send(200, {"ok": True})
                return
            if path == "/metrics" and method == "GET":
                self._send(200, service.monitoring.prometheus_text(),
                           "text/plain; version=0.0.4; charset=utf-8")
                return

            user, role, permissions = self._identity()
            body = self._json_body() if method in ("POST", "PUT") else {}
            segments = [segment for segment in path.split("/") if segment]
            if len(segments) < 3 or segments[:2] != ["api", "v1"]:
                raise NotFoundError("unknown endpoint")
            resource = segments[2]

            if resource == "models":
                self._handle_models(method, segments, query, body, user, role, permissions)
                return
            if resource == "lines":
                self._handle_lines(method, segments, body, user, role, permissions)
                return
            if resource == "archive":
                self._handle_archive(method, segments, query, body, user, role, permissions)
                return
            if resource == "monitoring":
                self._handle_monitoring(method, segments, query, body, user, role, permissions)
                return
            if resource == "validation":
                self._handle_validation(method, segments, query, body, user, role, permissions)
                return
            if resource == "verification":
                self._require(permissions, "audit_read")
                if method == "GET" and segments[3:] == ["esignatures"]:
                    self._send(200, verification.verify_esignatures(service))
                    return
                raise NotFoundError("unknown verification endpoint")
            if resource == "audit":
                self._require(permissions, "audit_read")
                if method == "GET" and len(segments) == 4 and segments[3] == "verify":
                    self._send(200, service.audit.verify())
                    return
                if method == "GET" and len(segments) == 3:
                    limit = int(query.get("limit", "100"))
                    self._send(200, {"events": service.audit.list_events(limit),
                                     "count": service.audit.count()})
                    return
                raise NotFoundError("unknown audit endpoint")
            raise NotFoundError("unknown endpoint")
        except CentralError as exc:
            self._send(exc.status, {"error": exc.message})
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
        except (KeyError, TypeError) as exc:
            self._send(400, {"error": f"bad request: {exc}"})
        except Exception as exc:  # pragma: no cover - defensive
            self._send(500, {"error": f"internal error: {exc}"})

    # -- resources ------------------------------------------------------
    def _handle_models(self, method, segments, query, body, user, role, permissions) -> None:
        service = self.service
        self._require(permissions, "read")
        if method == "GET" and len(segments) == 3:
            self._send(200, service.registry.list_models())
            return
        if method == "GET" and len(segments) == 4:
            self._send(200, service.registry.get(int(segments[3])))
            return
        if method == "POST" and len(segments) == 3:
            self._require(permissions, "admin")
            model = service.registry.register(
                version=int(body.get("version", 0)),
                artifact_sha256=str(body.get("artifact_sha256", "")),
                actor=user, role=role,
                artifact_size=int(body.get("artifact_size", 0) or 0),
                storage_uri=str(body.get("storage_uri", "")),
                training_data_sha256=str(body.get("training_data_sha256", "")),
                metrics=body.get("metrics") if isinstance(body.get("metrics"), dict) else None)
            self._send(201, model)
            return
        if method == "POST" and len(segments) == 5 and segments[4] == "transition":
            self._require(permissions, "esign")
            signer, meaning = self._signer_check(body, user)
            result = service.registry.transition(
                int(segments[3]), str(body.get("state", "")), signer, meaning, user, role)
            self._send(200, result)
            return
        if method == "POST" and len(segments) == 5 and segments[4] == "rollback":
            self._require(permissions, "esign")
            signer, meaning = self._signer_check(body, user)
            result = service.registry.rollback(
                int(segments[3]), signer, meaning, user, role)
            self._send(200, result)
            return
        raise NotFoundError("unknown models endpoint")

    def _handle_lines(self, method, segments, body, user, role, permissions) -> None:
        service = self.service
        self._require(permissions, "read")
        if len(segments) < 5 or segments[3] == "":
            raise NotFoundError("unknown lines endpoint")
        line_id = segments[3]
        if method == "GET" and segments[4:] == ["config"]:
            active = service.config.get_active(line_id)
            bounds = service.config.get_bounds(line_id)
            self._send(200, {
                "line_id": line_id,
                "config": active,
                "config_signature_valid": service.config.verify_active(active),
                "bounds": bounds,
                "bounds_signature_valid": service.config.verify_bounds(bounds) if bounds else False,
            })
            return
        if method == "GET" and segments[4:] == ["config", "history"]:
            self._send(200, {"line_id": line_id,
                             "history": service.config.history(line_id)})
            return
        if method == "PUT" and segments[4:] == ["bounds"]:
            self._require(permissions, "esign")
            signer, meaning = self._signer_check(body, user)
            bounds = body.get("bounds")
            if not isinstance(bounds, dict):
                raise ValueError("bounds object is required")
            result = service.config.set_bounds(line_id, bounds, signer, meaning, user, role)
            self._send(200, result)
            return
        if method == "PUT" and segments[4:] == ["config"]:
            self._require(permissions, "esign")
            signer, meaning = self._signer_check(body, user)
            config = body.get("config")
            if not isinstance(config, dict):
                raise ValueError("config object is required")
            result = service.config.update_config(line_id, config, signer, meaning, user, role)
            self._send(200, result)
            return
        raise NotFoundError("unknown lines endpoint")

    def _handle_archive(self, method, segments, query, body, user, role, permissions) -> None:
        service = self.service
        if method == "GET" and len(segments) == 4 and segments[3] == "records":
            self._require(permissions, "read")
            limit = int(query.get("limit", "100"))
            self._send(200, {
                "records": service.archive.list_records(query.get("line_id"), limit),
                "stats": service.archive.stats(),
            })
            return
        if method == "GET" and len(segments) == 5 and segments[3] == "blobs":
            self._require(permissions, "read")
            self._send(200, service.archive.get_blob(segments[4]))
            return
        if method == "POST" and len(segments) == 4 and segments[3] == "records":
            self._require(permissions, "read")
            content = None
            if body.get("content_base64"):
                import base64
                try:
                    content = base64.b64decode(body["content_base64"], validate=True)
                except Exception as exc:
                    raise ValueError("content_base64 is not valid base64") from exc
            record = service.archive.store(
                line_id=str(body.get("line_id", "")),
                kind=str(body.get("kind", "record")),
                metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
                actor=user, role=role, content=content,
                sequence=body.get("sequence"),
                retention_days=body.get("retention_days"))
            self._send(201, record)
            return
        if method == "POST" and len(segments) == 4 and segments[3] == "purge":
            self._require(permissions, "admin")
            now = None
            if body.get("now"):
                from datetime import datetime
                try:
                    now = datetime.fromisoformat(str(body["now"]))
                except ValueError as exc:
                    raise ValueError("now must be an ISO timestamp") from exc
            self._send(200, service.archive.purge_expired(
                user, role, now, dry_run=bool(body.get("dry_run", False))))
            return
        if len(segments) == 6 and segments[3] == "blobs" and segments[5] == "legal-hold" \
                and method == "POST":
            self._require(permissions, "admin")
            if "hold" not in body:
                raise ValueError("hold boolean is required")
            self._send(200, service.archive.set_legal_hold(
                segments[4], bool(body["hold"]), user, role))
            return
        if len(segments) == 6 and segments[3] == "blobs" and segments[5] == "purge" \
                and method == "POST":
            self._require(permissions, "admin")
            now = None
            if body.get("now"):
                from datetime import datetime
                now = datetime.fromisoformat(str(body["now"]))
            self._send(200, service.archive.request_purge(segments[4], user, role, now))
            return
        raise NotFoundError("unknown archive endpoint")

    def _handle_monitoring(self, method, segments, query, body, user, role, permissions) -> None:
        service = self.service
        self._require(permissions, "read")
        if method == "POST" and segments[3:] == ["ingest"]:
            result = service.monitoring.ingest(
                str(body.get("line_id", "")), str(body.get("prometheus", "")), actor=user)
            self._send(200, result)
            return
        if method == "GET" and segments[3:] == ["summary"]:
            self._send(200, service.monitoring.summary(query.get("line_id")))
            return
        raise NotFoundError("unknown monitoring endpoint")

    def _handle_validation(self, method, segments, query, body, user, role, permissions) -> None:
        service = self.service
        if method == "GET" and segments[3:] == ["reports"]:
            self._require(permissions, "read")
            limit = int(query.get("limit", "50"))
            reports = validation.list_reports(service, query.get("protocol"), limit)
            self._send(200, {"reports": reports, "count": len(reports)})
            return
        if method == "POST" and segments[3:] == ["runs"]:
            self._require(permissions, "esign")
            signer, meaning = self._signer_check(body, user)
            protocol = str(body.get("protocol", "ALL")).upper()
            report = validation.run_validation(
                protocol, service.signing_key, signer, meaning)
            stored = validation.save_report(service, report, user, role)
            self._send(201, stored)
            return
        if method == "POST" and len(segments) == 6 and segments[3] == "reports" \
                and segments[5] == "review":
            self._require(permissions, "esign")
            signer, meaning = self._signer_check(body, user)
            stored = validation.apply_review(service, segments[4], signer, meaning, role)
            self._send(200, stored)
            return
        raise NotFoundError("unknown validation endpoint")


def make_server(service: CentralService, host: str = "127.0.0.1", port: int = 8090) -> ThreadingHTTPServer:
    handler = type("BoundCentralHandler", (CentralHandler,), {"service": service})
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Central control plane service")
    parser.add_argument("--db", default="central/central.db")
    parser.add_argument("--archive-dir", default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--signing-key",
                        default=os.environ.get("CENTRAL_SIGNING_KEY", "central-dev-key"))
    parser.add_argument("--retention-days", type=int, default=365)
    args = parser.parse_args(argv)
    if args.signing_key in ("central-dev-key", ""):
        print("warning: CENTRAL_SIGNING_KEY is not configured; using the development key",
              file=sys.stderr, flush=True)
    service = CentralService(args.db, args.archive_dir, args.signing_key, args.retention_days)
    server = make_server(service, args.host, args.port)
    print(f"central control plane listening on http://{args.host}:{args.port} "
          f"(db={args.db})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
