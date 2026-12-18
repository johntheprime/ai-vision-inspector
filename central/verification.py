"""Cross-record e-signature verification for central control-plane artifacts.

Scans every signed artifact stored by the service (model registry transitions,
line configuration bounds and configs, validation reports) and verifies each
HMAC-SHA256 signature with the service signing key. Also offers CLI access:

    python3 -m central.verification --db central.db --signing-key "$KEY"
"""

from __future__ import annotations

import argparse
import json
import sys

from . import esign


def _check(results: dict, kind: str, ref: str, record: object,
           signature: object, key: str) -> None:
    results["checked"] += 1
    bucket = results["by_kind"].setdefault(kind, {"checked": 0, "invalid": 0})
    bucket["checked"] += 1
    if esign.verify(record, signature, key):
        return
    bucket["invalid"] += 1
    results["valid"] = False
    results["failures"].append({
        "kind": kind,
        "ref": ref,
        "signer": signature.get("signer") if isinstance(signature, dict) else None,
    })


def strip_report_signatures(report: dict) -> dict:
    """Return the canonical body of a validation report without signatures."""
    return {key: value for key, value in report.items()
            if key not in ("signature", "review_signature")}


def verify_report(report: dict, signing_key: str) -> dict:
    """Verify executor and (optional) reviewer signatures on a report."""
    body = strip_report_signatures(report)
    execution_valid = esign.verify(body, report.get("signature"), signing_key)
    review_signature = report.get("review_signature")
    review_valid = None
    reviewer = None
    if review_signature is not None:
        review_valid = esign.verify({**body, "signature": report.get("signature")},
                                    review_signature, signing_key)
        if isinstance(review_signature, dict):
            reviewer = review_signature.get("signer")
    return {
        "signature_valid": execution_valid,
        "review_signature_valid": review_valid,
        "reviewer": reviewer,
        "valid": execution_valid and (review_valid is not False),
    }


def verify_esignatures(service) -> dict:
    """Verify every stored e-signature on the service database."""
    key = service.signing_key
    results = {
        "valid": True,
        "checked": 0,
        "failures": [],
        "by_kind": {},
    }
    with service.lock:
        rows = service.db.execute(
            "SELECT * FROM model_transitions ORDER BY id ASC").fetchall()
        for row in rows:
            record = json.loads(row["record_json"])
            signature = json.loads(row["esign_json"])
            _check(results, "model_transition", f"model v{row['version']} transition #{row['id']}",
                   record, signature, key)

        rows = service.db.execute(
            "SELECT * FROM line_configs ORDER BY line_id, config_version").fetchall()
        for row in rows:
            record = {
                "line_id": row["line_id"],
                "config_version": row["config_version"],
                "config": json.loads(row["config_json"]),
            }
            signature = json.loads(row["signature_json"])
            _check(results, "line_config",
                   f"{row['line_id']} config v{row['config_version']}",
                   record, signature, key)

        rows = service.db.execute(
            "SELECT * FROM config_bounds ORDER BY line_id").fetchall()
        for row in rows:
            record = {
                "line_id": row["line_id"],
                "bounds": json.loads(row["bounds_json"]),
            }
            signature = json.loads(row["signature_json"])
            _check(results, "config_bounds", f"{row['line_id']} bounds",
                   record, signature, key)

        rows = service.db.execute(
            "SELECT * FROM validation_reports ORDER BY id ASC").fetchall()
        for row in rows:
            report = json.loads(row["report_json"])
            body = strip_report_signatures(report)
            _check(results, "validation_report", f"{row['protocol']} {row['report_id']}",
                   body, report.get("signature"), key)
            review_signature = report.get("review_signature")
            if review_signature is not None:
                _check(results, "validation_review", f"{row['protocol']} {row['report_id']}",
                       {**body, "signature": report.get("signature")},
                       review_signature, key)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify stored central e-signatures")
    parser.add_argument("--db", default="central/central.db")
    parser.add_argument("--archive-dir", default=None)
    parser.add_argument("--signing-key", default="")
    args = parser.parse_args(argv)
    if not args.signing_key:
        parser.error("--signing-key is required")
    from .service import CentralService
    service = CentralService(args.db, args.archive_dir, args.signing_key)
    try:
        result = verify_esignatures(service)
    finally:
        service.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
