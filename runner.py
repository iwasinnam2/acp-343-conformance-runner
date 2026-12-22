#!/usr/bin/env python3
"""Standalone in-memory reference conformance harness for agentic-commerce-protocol PR #343.

Target: cleitonaugusto/agentic-commerce-protocol @ ceb8ebca85554bfcedaf2627836e295759e5ba42
Vectors: upstream/examples/unreleased/conformance.approved_completion.json
Schema:  upstream/spec/unreleased/json-schema/schema.agentic_checkout.json (draft 2020-12)

This is a test driver around a minimal reference checkout state machine.
It is NOT a production checkout store. PSP and clocks are test doubles.
Outcomes are computed by the state machine from session/complete inputs;
no expected outcome is keyed by case id.
"""
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UPSTREAM = ROOT / "upstream"
VECTORS_PATH = UPSTREAM / "examples" / "unreleased" / "conformance.approved_completion.json"
SCHEMA_PATH = UPSTREAM / "spec" / "unreleased" / "json-schema" / "schema.agentic_checkout.json"
OPENAPI_PATH = UPSTREAM / "spec" / "unreleased" / "openapi" / "openapi.agentic_checkout.yaml"
TARGET_COMMIT = "ceb8ebca85554bfcedaf2627836e295759e5ba42"
# Seller-clock advisory skew threshold (seconds). Vectors pin no threshold;
# 4d/4e exercise offsets of 30s / excess of 20s. Wider than any vector excess.
SKEW_THRESHOLD_S = 300
# Symbolic token timeline: expires_at "T" maps to this instant.
T_INSTANT = 1000

CURRENCY_RE = re.compile(r"^[a-z]{3}$")


# ---------------------------------------------------------------- JCS (RFC 8785)
def jcs_serialize(value) -> str:
    """Strict JCS-style serialization for the harness value domain.

    No insignificant whitespace, object keys sorted, strings emitted as
    UTF-8 (ensure_ascii=False: non-ASCII and '/' are not escaped), array
    order preserved. Integers only for numbers (amounts are minor units).
    """
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, bool):
        raise TypeError("bool handled above")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        raise TypeError(f"non-integer number outside harness domain: {value!r}")
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(jcs_serialize(v) for v in value) + "]"
    if isinstance(value, dict):
        parts = []
        for k in sorted(value.keys()):
            parts.append(json.dumps(k, ensure_ascii=False, separators=(",", ":")) + ":" + jcs_serialize(value[k]))
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"unsupported type for JCS: {type(value)!r}")


def line_items_hash(line_items) -> str:
    """SHA-256 (lowercase hex) over JCS of [[id, quantity, total], ...].

    Accepts vector shorthand [id, qty, total] entries or full LineItem
    objects ({id, quantity/item.quantity, totals[type=total].amount|total}).
    """
    vec = []
    for li in line_items:
        if isinstance(li, list):
            vec.append([li[0], li[1], li[2]])
        elif isinstance(li, dict):
            lid = li["id"]
            qty = li.get("quantity", (li.get("item") or {}).get("quantity"))
            total = None
            for t in li.get("totals", []) or []:
                if t.get("type") == "total":
                    total = t.get("amount")
                    break
            if total is None:
                total = li.get("total")
            vec.append([lid, qty, total])
        else:
            raise TypeError(f"unsupported line item shape: {li!r}")  # noqa: E501
    return hashlib.sha256(jcs_serialize(vec).encode("utf-8")).hexdigest()


def jcs_self_test(vectors_doc) -> dict:
    """Verify JCS against digests published inside the fetched vector file."""
    out = {}
    published = vectors_doc["line_items_hash"]
    got = line_items_hash(vectors_doc["line_items_hash_input"])
    out["published_input"] = {"input": vectors_doc["line_items_hash_input"], "expected": published, "got": got, "match": got == published}
    by_id = {c["id"]: c for c in vectors_doc["cases"]}
    for cid in ("6a-two-items-jcs-hash", "6b-two-items-escaped-hash"):
        c = by_id[cid]
        inp = c.get("line_items_hash_input") or c["session"]["line_items"]
        expected = c["complete"]["approved_purchase"]["line_items_hash"]
        got = line_items_hash(inp)
        out[cid] = {"input": inp, "expected": expected, "got": got, "match": got == expected}
    # 6b's approved hash is the ASCII-escaped digest, so UTF-8 JCS must diverge from it.
    out["6b-two-items-escaped-hash"]["utf8_diverges_from_6b"] = (
        out["6b-two-items-escaped-hash"]["got"] != out["6b-two-items-escaped-hash"]["expected"])
    ascii_escaped = json.dumps(by_id["6a-two-items-jcs-hash"]["session"]["line_items"], ensure_ascii=True, separators=(",", ":"))
    out["ascii_escaped_6a_digest"] = hashlib.sha256(ascii_escaped.encode("utf-8")).hexdigest()
    out["ascii_escaped_matches_6b"] = out["ascii_escaped_6a_digest"] == by_id["6b-two-items-escaped-hash"]["complete"]["approved_purchase"]["line_items_hash"]
    return out

# ------------------------------------------------------------- time / PSP stubs
def parse_clock_label(label):
    if label is None:
        return None
    s = str(label).strip()
    if s == "after T":
        return 10 ** 9
    if s == "T":
        return 0
    m = re.fullmatch(r"T([+-]\d+)", s)
    if m:
        return int(m.group(1))
    try:
        return int(s)
    except ValueError:
        return None


class StubPSP:
    """Stubbed PSP on its own clock (the committing party for tokens)."""

    def __init__(self):
        self.calls = 0

    def authorize(self, *, at_offset, token_expires_offset, requires_auth=False,
                  auth_metadata_available=True, second_challenge=False):
        self.calls += 1
        if token_expires_offset is not None and at_offset is not None and at_offset > token_expires_offset:
            return {"verdict": "token_expired", "psp_called": True, "refused_by": "delegated_token"}
        if second_challenge:
            return {"verdict": "decline_second_challenge", "psp_called": True, "refused_by": "psp"}
        if requires_auth:
            if auth_metadata_available:
                return {"verdict": "authentication_required", "psp_called": True, "refused_by": None}
            return {"verdict": "decline_no_metadata", "psp_called": True, "refused_by": "psp"}
        return {"verdict": "approved", "psp_called": True, "refused_by": None}


def compute_total(session) -> int:
    if session.get("line_items") and isinstance(session["line_items"][0], list):
        items = sum(int(li[2]) for li in session["line_items"])
    else:
        items = sum(int(next(t["amount"] for t in li["totals"] if t["type"] == "total")) for li in session.get("line_items", []))
    return items + int(session.get("fulfillment", 0)) + int(session.get("tax", 0))


def recomputed_approved(session) -> dict:
    return {
        "amount": compute_total(session),
        "currency": (session.get("currency") or "usd").lower(),
        "line_items_hash": line_items_hash(session["line_items"]),
    }

def _json_text(v) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)


def diff_changes(before, after) -> list:
    """SessionChange list (field/from/to/reason) between two stored sessions."""
    changes = []
    keys = sorted(set(list(before.keys()) + list(after.keys())) - {"revision", "total", "status", "authentication_hold", "_approved_snapshot"})
    for k in keys:
        b, a = before.get(k), after.get(k)
        if b == a:
            continue
        if k == "disclosures":
            bl, al = b or [], a or []
            for i in range(min(len(bl), len(al))):
                if bl[i] != al[i]:
                    changes.append({"field": "$.line_items[0].disclosures", "from": _json_text(bl[i]), "to": _json_text(al[i]), "reason": "changed"})
                    break
            else:
                changes.append({"field": "$.line_items[0].disclosures", "from": _json_text(b), "to": _json_text(a), "reason": "changed"})
            continue
        if k == "line_item_fields":
            for i in range(max(len(b or []), len(a or []))):
                bb, aa = (b or [{}] * 99)[i] if i < len(b or []) else {}, (a or [{}] * 99)[i] if i < len(a or []) else {}
                for sub in sorted(set(list(bb.keys()) + list(aa.keys()))):
                    if bb.get(sub) != aa.get(sub):
                        changes.append({"field": f"$.line_items[{i}].{sub}", "from": _json_text(bb.get(sub)), "to": _json_text(aa.get(sub)), "reason": "changed"})
            continue
        if k == "links":
            bl, al = b or [], a or []
            for i in range(max(len(bl), len(al))):
                bb = bl[i] if i < len(bl) else None
                aa = al[i] if i < len(al) else None
                if bb != aa:
                    changes.append({"field": f"$.links[{i}]", "from": _json_text(bb), "to": _json_text(aa), "reason": "changed"})
                    break
            continue
        if k == "fulfillment_options":
            bl, al = b or [], a or []
            done = False
            for i in range(max(len(bl), len(al))):
                bb = bl[i] if i < len(bl) else {}
                aa = al[i] if i < len(al) else {}
                for sub in ("latest_delivery_time", "earliest_delivery_time"):
                    if (bb or {}).get(sub) != (aa or {}).get(sub):
                        changes.append({"field": f"$.fulfillment_options[{i}].{sub}", "from": _json_text((bb or {}).get(sub)), "to": _json_text((aa or {}).get(sub)), "reason": "changed"})
                        done = True
                        break
                if done:
                    break
            continue
        changes.append({"field": k if k.startswith("$") else f"$.{k}",
                        "from": b if isinstance(b, (int, str)) else _json_text(b),
                        "to": a if isinstance(a, (int, str)) else _json_text(a),
                        "reason": "changed"})
    return changes


def apply_seller_update(session, update):
    before = copy.deepcopy(session)
    changed = False
    for k, v in (update or {}).items():
        if k in ("new_revision", "session_status_after"):
            continue
        if session.get(k) != v:
            session[k] = copy.deepcopy(v)
            changed = True
    if changed:
        session["total"] = compute_total(session)
        if update.get("new_revision") is not None:
            session["revision"] = update["new_revision"]
    if changed and session.get("status") == "authentication_required":
        session["status"] = "ready_for_payment"
        session.pop("authentication_hold", None)
    return {"changed": changed, "before": before}

def session_snapshot(session, messages=None):
    """Schema-shaped CheckoutSession for a 409 body (CheckoutSessionBase)."""
    line_items = []
    fields = session.get("line_item_fields") or []
    for i, li in enumerate(session.get("line_items", [])):
        if isinstance(li, list):
            item = {"id": li[0]}
            entry = {"id": f"li_{i+1}", "item": item, "quantity": li[1],
                     "totals": [{"type": "total", "display_text": "Total", "amount": li[2]}]}
        else:
            entry = copy.deepcopy(li)
        extra = fields[i] if i < len(fields) else {}
        for k, v in (extra or {}).items():
            if k == "disclosures" and isinstance(v, list):
                entry["disclosures"] = [{"type": "disclaimer", "content_type": "plain", "content": _json_text(d)} if not isinstance(d, dict) else d for d in v]
            else:
                entry[k] = copy.deepcopy(v)
        line_items.append(entry)
    fulfillment_options = []
    for o in session.get("fulfillment_options", []) or []:
        opt = {"type": "shipping", "id": "ship_1", "title": "Standard", "totals": [{"type": "fulfillment", "display_text": "Fulfillment", "amount": int(session.get("fulfillment", 0))}]}
        for k in ("earliest_delivery_time", "latest_delivery_time"):
            if k in o:
                opt[k] = o[k]
        fulfillment_options.append(opt)
    snap = {
        "id": "cs_harness",
        "revision": session.get("revision"),
        "status": session.get("status", "ready_for_payment"),
        "currency": (session.get("currency") or "usd").lower(),
        "line_items": line_items,
        "fulfillment_options": fulfillment_options,
        "totals": [
            {"type": "subtotal", "display_text": "Subtotal", "amount": sum(e["totals"][0]["amount"] for e in line_items)},
            {"type": "fulfillment", "display_text": "Fulfillment", "amount": int(session.get("fulfillment", 0))},
            {"type": "tax", "display_text": "Tax", "amount": int(session.get("tax", 0))},
            {"type": "total", "display_text": "Total", "amount": compute_total(session)},
        ],
        "messages": messages or [],
        "links": copy.deepcopy(session.get("links") or []),
        "capabilities": {"session_revision": True},
        "locale": session.get("locale", "en"),
    }
    if session.get("fulfillment_details") is not None:
        snap["fulfillment_details"] = copy.deepcopy(session["fulfillment_details"])
    hold = session.get("authentication_hold") or {}
    if session.get("status") == "authentication_required" and hold.get("authentication_metadata") is not None:
        snap["authentication_metadata"] = copy.deepcopy(hold["authentication_metadata"])
    return snap


def make_conflict_body(code, session, changes, same_total):
    body = {
        "type": "invalid_request",
        "code": code,
        "message": "The session changed after the buyer approved it" if code == "session_changed" else "The purchase no longer matches what the buyer approved",
        "param": "$.expected_revision" if code == "session_changed" else "$.approved_purchase",
    }
    messages = []
    if code == "session_changed" and same_total and changes:
        messages.append({"type": "error", "code": "conflict", "severity": "medium",
                         "resolution": "requires_buyer_review", "param": changes[0]["field"],
                         "content_type": "plain", "content": "This term changed since approval; please review."})
    if code == "session_changed":
        body["session"] = session_snapshot(session, messages)
        if changes:
            body["changes"] = changes
    return body


AUTH_METADATA = {
    "acquirer_details": {"acquirer_bin": "123456", "acquirer_country": "US",
                         "acquirer_merchant_id": "mh_1", "merchant_name": "Harness Seller"},
    "directory_server": "visa",
}

class ReferenceStore:
    """In-memory reference checkout: session + idempotency + refusal stores."""

    def __init__(self, session_seed):
        self.session = copy.deepcopy(session_seed)
        self.session.setdefault("status", "ready_for_payment")
        self.session.setdefault("currency", "usd")
        self.session.setdefault("locale", "en")
        self.psp = StubPSP()
        self.idempotency = {}
        self.refusals = []
        self.orders = 0
        self.charged_total = 0

    # -- refusal retention (§6.9 minimal + extended diagnostic, kept separate)
    def retain_refusal(self, *, code, received_approved, current_session, expected_revision, changes):
        rec = recomputed_approved(current_session)
        minimal = {"code": code, "approved_purchase": copy.deepcopy(received_approved),
                   "recomputed": rec, "charged": False, "charged_total": 0}
        # §6.9 (ceb8ebc): a session_changed record also carries both revisions.
        if code == "session_changed":
            minimal["expected_revision"] = expected_revision
            minimal["revision"] = current_session.get("revision")
        extended = {"expected_revision": expected_revision,
                    "current_revision": current_session.get("revision"),
                    "changes": copy.deepcopy(changes)}
        entry = {"minimal_6_9": minimal, "extended_diagnostic": extended}
        self.refusals.append(entry)
        return entry

    def _conflict(self, code, complete, changes):
        approved = complete.get("approved_purchase") or {}
        same_total = compute_total(self.session) == approved.get("amount")
        body = make_conflict_body(code, self.session, changes, same_total)
        self.retain_refusal(code=code, received_approved=approved, current_session=self.session,
                            expected_revision=complete.get("expected_revision"), changes=changes)
        return {"status": 409, "code": code, "type": "invalid_request", "param": body["param"],
                "body": body, "psp_called": False, "refused_by": None, "charged_total": 0,
                "session_status": self.session.get("status"), "revision": self.session.get("revision")}

    def _record(self, key, complete, outcome):
        if key:
            self.idempotency[key] = {"request_jcs": jcs_serialize(_request_digest_input(complete)),
                                     "approved_purchase": copy.deepcopy(complete.get("approved_purchase")),
                                     "outcome": copy.deepcopy(outcome)}

    def complete(self, complete, *, token_expires_offset=None, first_outcome=None,
                 requires_auth=False, auth_metadata_available=True, second_challenge=False):
        """Run one complete request. `first_outcome` seeds a prior attempt."""
        if first_outcome is not None:
            key = first_outcome.get("idempotency_key") or complete.get("idempotency_key")
            if first_outcome.get("committed") and not first_outcome.get("response_lost"):
                pass  # seeded committed attempt without loss: recorded below as committed
            # Seed the prior attempt through the same machinery where possible.
            self._seed_first(first_outcome, token_expires_offset)
        key = complete.get("idempotency_key")
        # Idempotency / replay (§6.2 / §6.3 / §6.9) before any fresh check.
        if key and key in self.idempotency:
            prior = self.idempotency[key]
            if jcs_serialize(_request_digest_input(complete)) != prior["request_jcs"]:
                return {"status": 422, "code": "idempotency_conflict", "type": "invalid_request",
                        "param": "$.idempotency_key", "psp_called": False, "refused_by": None,
                        "charged_total": self.charged_total if prior["outcome"]["status"] == 200 else 0,
                        "session_status": self.session.get("status"), "revision": self.session.get("revision"),
                        "body": {"type": "invalid_request", "code": "idempotency_conflict",
                                 "message": "Idempotency-Key reused with a different request body",
                                 "param": "$.idempotency_key"}}
            if prior.get("recorded"):
                out = copy.deepcopy(prior["outcome"])
                out["psp_called"] = False
                out["replayed"] = True
                return out
            # Prior attempt ended 5xx / no response: fall through, re-run fresh.
        return self._complete_fresh(complete, token_expires_offset=token_expires_offset,
                                    requires_auth=requires_auth, auth_metadata_available=auth_metadata_available,
                                    second_challenge=second_challenge)

    def _seed_first(self, first, token_expires_offset):
        """Seed a prior attempt described by a vector `first` block."""
        key = first.get("idempotency_key")
        result = str(first.get("result") or "")
        if result.startswith("5xx") or first.get("committed") is False:
            if key and key not in self.idempotency:
                self.idempotency[key] = {"request_jcs": jcs_serialize(_request_digest_input(first)),
                                         "approved_purchase": copy.deepcopy(first.get("approved_purchase")),
                                         "outcome": {"status": 503}, "recorded": False}
            return
        if "409" in result:
            code = "purchase_changed" if "purchase" in result else "session_changed"
            outcome = self._conflict(code, first, [])
            if key:
                self.idempotency[key] = {"request_jcs": jcs_serialize(_request_digest_input(first)),
                                         "approved_purchase": copy.deepcopy(first.get("approved_purchase")),
                                         "outcome": copy.deepcopy(outcome), "recorded": True}
            return
        if result == "200 authentication_required":
            session = self.session
            session["status"] = "authentication_required"
            session["authentication_hold"] = {
                "credential": first.get("credential"),
                "authentication_metadata": copy.deepcopy(AUTH_METADATA),
                "token_expires_offset": parse_clock_label(first.get("token_expires_at")) if first.get("token_expires_at") else token_expires_offset,
                "authentication_result_consumed": False,
            }
            outcome = {"status": 200, "code": None, "type": None, "param": None, "psp_called": True,
                       "refused_by": None, "charged_total": 0, "session_status": "authentication_required",
                       "revision": session.get("revision")}
            if key:
                self.idempotency[key] = {"request_jcs": jcs_serialize(_request_digest_input(first)),
                                         "approved_purchase": copy.deepcopy(first.get("approved_purchase")),
                                         "outcome": copy.deepcopy(outcome), "recorded": True}
            return
        if first.get("committed"):
            self.orders += 1
            self.charged_total = compute_total(self.session)
            self.session["status"] = "completed"
            outcome = {"status": 200, "code": None, "type": None, "param": None, "psp_called": True,
                       "refused_by": None, "charged_total": self.charged_total,
                       "orders_created": self.orders, "session_status": "completed",
                       "revision": self.session.get("revision")}
            if key:
                self.idempotency[key] = {"request_jcs": jcs_serialize(_request_digest_input(first)),
                                         "approved_purchase": copy.deepcopy(first.get("approved_purchase")),
                                         "outcome": copy.deepcopy(outcome), "recorded": True}
            return

    def _complete_fresh(self, complete, *, token_expires_offset=None, requires_auth=False,
                        auth_metadata_available=True, second_challenge=False):
        carried = {k: v for k, v in complete.items()
                   if k in ("fulfillment_details",) and self.session.get(k) != v}
        if carried:
            for k, v in carried.items():
                self.session[k] = copy.deepcopy(v)
            self.session["revision"] = f"{self.session.get('revision')}_carried"
        at_offset = parse_clock_label(complete.get("at"))
        seller_offset = complete.get("seller_clock_offset_s") or 0
        hold = self.session.get("authentication_hold")
        held = self.session.get("status") == "authentication_required" and hold is not None
        # Advisory seller-clock hold-back only; never an expiry verdict.
        seller_ahead = (token_expires_offset is not None and at_offset is not None
                        and (at_offset + seller_offset) > token_expires_offset
                        and abs(seller_offset) > SKEW_THRESHOLD_S)
        if seller_ahead:
            return {"status": 409, "code": "token_expired_seller_advisory", "type": "invalid_request",
                    "param": "$.payment_data", "psp_called": False, "refused_by": "seller_clock_advisory",
                    "charged_total": 0, "session_status": self.session.get("status"),
                    "revision": self.session.get("revision")}
        if held and not complete.get("authentication_result"):
            return {"status": 400, "code": "requires_3ds", "type": "invalid_request",
                    "param": "$.authentication_result", "psp_called": False, "refused_by": None,
                    "charged_total": 0, "orders_created": self.orders,
                    "session_status": self.session.get("status"), "revision": self.session.get("revision"),
                    "body": {"type": "invalid_request", "code": "requires_3ds",
                             "message": "Authentication result required while session is held",
                             "param": "$.authentication_result"}}
        if held and complete.get("authentication_result") and complete.get("credential") != hold.get("credential"):
            return {"status": 422, "code": "invalid_request", "type": "invalid_request",
                    "param": "$.payment_data.instrument.credential", "psp_called": False, "refused_by": None,
                    "charged_total": 0, "session_status": self.session.get("status"),
                    "revision": self.session.get("revision"),
                    "body": {"type": "invalid_request", "code": "invalid_request",
                             "message": "Credential differs from the authenticated credential",
                             "param": "$.payment_data.instrument.credential"}}
        # 1) expected_revision FIRST.
        expected = complete.get("expected_revision")
        if expected is not None and expected != self.session.get("revision"):
            snap = self.session.get("_approved_snapshot")
            changes = diff_changes(snap, self.session) if snap else []
            out = self._conflict("session_changed", complete, changes)
            self._record(complete.get("idempotency_key"), complete, {**out, "recorded": True})
            return out
        # 2) approved_purchase SECOND.
        approved = complete.get("approved_purchase")
        if approved is not None:
            rec = recomputed_approved(self.session)
            ok = (isinstance(approved.get("amount"), int) and not isinstance(approved.get("amount"), bool)
                  and CURRENCY_RE.match(str(approved.get("currency") or "")) is not None
                  and approved.get("currency") == rec["currency"]
                  and approved.get("amount") == rec["amount"]
                  and approved.get("line_items_hash") == rec["line_items_hash"])
            if not ok:
                out = self._conflict("purchase_changed", complete, [])
                self._record(complete.get("idempotency_key"), complete, {**out, "recorded": True})
                return out
        return self._psp_outcome(complete, at_offset=at_offset, token_expires_offset=token_expires_offset,
                                 requires_auth=requires_auth, auth_metadata_available=auth_metadata_available,
                                 second_challenge=second_challenge)

    def _psp_outcome(self, complete, *, at_offset, token_expires_offset, requires_auth,
                     auth_metadata_available, second_challenge):
        verdict = self.psp.authorize(at_offset=at_offset, token_expires_offset=token_expires_offset,
                                     requires_auth=requires_auth, auth_metadata_available=auth_metadata_available,
                                     second_challenge=second_challenge)
        if verdict["verdict"] == "token_expired":
            return {"status": 402, "code": "token_expired", "type": None, "param": None,
                    "psp_called": True, "refused_by": "delegated_token", "charged_total": 0,
                    "session_status": self.session.get("status"), "revision": self.session.get("revision")}
        if verdict["verdict"] in ("decline_no_metadata", "decline_second_challenge"):
            self.session["status"] = "ready_for_payment"
            self.session.pop("authentication_hold", None)
            return {"status": 402, "code": "payment_declined", "type": None, "param": None,
                    "psp_called": True, "refused_by": "psp", "charged_total": 0,
                    "orders_created": self.orders, "session_status": self.session.get("status"),
                    "revision": self.session.get("revision")}
        if verdict["verdict"] == "authentication_required":
            self.session["status"] = "authentication_required"
            self.session["authentication_hold"] = {
                "credential": complete.get("credential"),
                "authentication_metadata": copy.deepcopy(AUTH_METADATA) if auth_metadata_available else None,
                "token_expires_offset": token_expires_offset,
                "authentication_result_consumed": False,
            }
            out = {"status": 200, "code": None, "type": None, "param": None, "psp_called": True,
                   "refused_by": None, "charged_total": 0, "session_status": "authentication_required",
                   "revision": self.session.get("revision"),
                   "authentication_metadata": copy.deepcopy(AUTH_METADATA) if auth_metadata_available else None}
            self._record(complete.get("idempotency_key"), complete, {**out, "recorded": True})
            return out
        self.orders += 1
        self.charged_total = compute_total(self.session)
        self.session["status"] = "completed"
        self.session.pop("authentication_hold", None)
        out = {"status": 200, "code": None, "type": None, "param": None, "psp_called": True,
               "refused_by": None, "charged_total": self.charged_total, "orders_created": self.orders,
               "session_status": "completed", "revision": self.session.get("revision")}
        self._record(complete.get("idempotency_key"), complete, {**out, "recorded": True})
        return out


def _request_digest_input(req) -> dict:
    """Body fields that define request equivalence (§6.2) for the harness."""
    keep = {}
    for k in ("expected_revision", "approved_purchase", "authentication_result",
              "credential", "fulfillment_details"):
        if k in req:
            keep[k] = req[k]
    return keep


def issuer_flags(case):
    """Generic reading of the free-text `issuer` field (no case-id branching)."""
    text = (case.get("issuer") or "").lower()
    out = {"requires_auth": False, "metadata_available": True, "second_challenge": False}
    if "authentication" in text:
        out["requires_auth"] = True
    if "no authentication_metadata" in text or "only a decline" in text:
        out["metadata_available"] = False
    if "again after" in text or "second" in text:
        out["second_challenge"] = True
    return out

# ------------------------------------------------------------- case driver
def run_case(case):
    store = ReferenceStore(case["session"])
    # Approved snapshot (pre-update session the buyer approved).
    store.session["_approved_snapshot"] = copy.deepcopy(store.session)
    token = case.get("token") or {}
    token_exp = parse_clock_label(token.get("expires_at")) if token.get("expires_at") else None
    flags = issuer_flags(case)
    first = case.get("first")
    # 7f: hold expiry comes from first.token_expires_at when present.
    if first and first.get("token_expires_at"):
        token_exp = parse_clock_label(first["token_expires_at"])
    # Seed `first` BEFORE applying `update` (committed/hold firsts act on rev_1).
    pre_update_snapshot = copy.deepcopy(store.session)
    if first:
        store.complete({**first, "idempotency_key": first.get("idempotency_key")},
                       token_expires_offset=token_exp, first_outcome=first,
                       requires_auth=False, auth_metadata_available=True, second_challenge=False) \
            if False else None
        # _seed_first is invoked inside complete(); call it directly pre-update.
        store._seed_first(first, token_exp)
        # Restore approved snapshot view: seeding may have completed the session;
        # keep _approved_snapshot as the original approved state.
        store.session["_approved_snapshot"] = pre_update_snapshot
    update_info = apply_seller_update(store.session, case.get("update")) if case.get("update") else {"changed": False, "before": copy.deepcopy(store.session)}
    # For 7h the update is the hold-ending update; apply_seller_update already
    # cleared the hold because the session was held. Ensure snapshot retained.
    if "_approved_snapshot" not in store.session:
        store.session["_approved_snapshot"] = pre_update_snapshot
    complete = copy.deepcopy(case["complete"])
    # No-`first` 3DS cases (7c/7d/7i-second-challenge): issuer text drives PSP.
    outcome = store.complete(complete, token_expires_offset=token_exp,
                             requires_auth=flags["requires_auth"] and not first,
                             auth_metadata_available=flags["metadata_available"],
                             second_challenge=flags["second_challenge"] and not bool(complete.get("authentication_result")) is False and flags["second_challenge"])
    plain = {k: v for k, v in outcome.items() if k != "body"}
    return {
        "id": case["id"],
        "proposed": case.get("status") == "proposed",
        "input": {"session": case.get("session"), "update": case.get("update"),
                  "first": case.get("first"), "token": case.get("token"),
                  "issuer": case.get("issuer"), "approved": case.get("approved"),
                  "complete": case.get("complete")},
        "actual": plain,
        "body": outcome.get("body"),
        "refusals": copy.deepcopy(store.refusals),
        "orders_created": store.orders,
        "charged_total": store.charged_total if outcome.get("replayed") else outcome.get("charged_total", 0),
        "revision_after": store.session.get("revision"),
        "revision_after_update": store.session.get("_approved_snapshot", {}).get("revision") if False else None,
        "update_changed": update_info.get("changed"),
        "session_status_after": store.session.get("status"),
    }


def message_for(body):
    if not body:
        return None, None
    sess = body.get("session") or {}
    for m in sess.get("messages", []) or []:
        return m.get("resolution"), m.get("param")
    return None, None

def judge(case, result):
    """Compare actual vs expect generically. Returns (verdict, notes)."""
    exp = case.get("expect", {})
    act = result["actual"]
    notes, failures = [], []

    def fail(msg):
        failures.append(msg)

    st = exp.get("status")
    if st is not None:
        if isinstance(st, int):
            if act.get("status") != st:
                fail(f"status: expected {st}, got {act.get('status')}")
        elif st == "4xx":
            if not (400 <= int(act.get("status") or 0) < 500):
                fail(f"status: expected 4xx, got {act.get('status')}")
        elif isinstance(st, str) and (st == "decline" or st.startswith("decline")):
            if act.get("code") != "payment_declined":
                fail(f"status: expected decline, got status={act.get('status')} code={act.get('code')}")
        elif st == "refused as for an expired token":
            if act.get("refused_by") != "delegated_token":
                fail(f"status: expected refused-as-expired-token, got refused_by={act.get('refused_by')} status={act.get('status')}")
        else:
            notes.append(f"unrecognised expect.status {st!r}; not asserted")
    if "code" in exp and exp["code"] != act.get("code"):
        fail(f"code: expected {exp['code']!r}, got {act.get('code')!r}")
    if "type" in exp and exp["type"] != act.get("type"):
        fail(f"type: expected {exp['type']!r}, got {act.get('type')!r}")
    if "param" in exp and exp["param"] != act.get("param"):
        fail(f"param: expected {exp['param']!r}, got {act.get('param')!r}")
    if "psp_called" in exp and exp["psp_called"] != act.get("psp_called"):
        fail(f"psp_called: expected {exp['psp_called']}, got {act.get('psp_called')}")
    if "charged_total" in exp:
        got = result.get("charged_total", act.get("charged_total"))
        if exp["charged_total"] != got:
            fail(f"charged_total: expected {exp['charged_total']}, got {got}")
    if "charged" in exp:
        got = result.get("charged_total", act.get("charged_total"))
        if exp["charged"] != (got > 0):
            fail(f"charged: expected {exp['charged']}, got charged_total={got}")
    if "refused_by" in exp:
        if exp["refused_by"] == "delegated_token" and act.get("refused_by") != "delegated_token":
            fail(f"refused_by: expected delegated_token, got {act.get('refused_by')}")
        elif exp["refused_by"] == "not approved_purchase":
            if act.get("code") == "purchase_changed":
                fail("refused_by: expected NOT approved_purchase, but approval check refused")
            elif act.get("status") == 200:
                notes.append("approved_purchase alone does not refuse; charge proceeded (5f floor)")
            elif act.get("code") == "session_changed":
                fail("refused_by: expected not approved_purchase; got session_changed (no expected_revision sent)")
        elif exp["refused_by"] != act.get("refused_by"):
            fail(f"refused_by: expected {exp['refused_by']!r}, got {act.get('refused_by')!r}")
    if "session_status" in exp and exp["session_status"] != act.get("session_status"):
        fail(f"session_status: expected {exp['session_status']!r}, got {act.get('session_status')!r}")
    if "session_status_not" in exp and exp["session_status_not"] == act.get("session_status"):
        fail(f"session_status_not: got forbidden status {act.get('session_status')!r}")
    if "revision_after" in exp and exp["revision_after"] != result.get("revision_after"):
        fail(f"revision_after: expected {exp['revision_after']!r}, got {result.get('revision_after')!r}")
    if "revision_after_update" in exp and exp["revision_after_update"] != result.get("revision_after"):
        fail(f"revision_after_update: expected {exp['revision_after_update']!r}, got {result.get('revision_after')!r}")
    if "orders_created" in exp and exp["orders_created"] != act.get("orders_created", result.get("orders_created")):
        fail(f"orders_created: expected {exp['orders_created']}, got {act.get('orders_created', result.get('orders_created'))}")
    if "not" in exp and isinstance(exp["not"], str) and "decline" in exp["not"].lower():
        if act.get("code") == "payment_declined":
            fail("not: expected non-decline, got payment_declined")
    if "message_resolution" in exp or "message_param" in exp:
        res, prm = message_for(result.get("body"))
        if "message_resolution" in exp and exp["message_resolution"] != res:
            fail(f"message_resolution: expected {exp['message_resolution']!r}, got {res!r}")
        if "message_param" in exp and exp["message_param"] != prm:
            fail(f"message_param: expected {exp['message_param']!r}, got {prm!r}")
    if "refusal_record" in exp:
        want = exp["refusal_record"]
        recs = [r["minimal_6_9"] for r in result.get("refusals", [])]
        match = any(r.get("code") == want.get("code") and r.get("approved_purchase") == want.get("approved_purchase")
                    and r.get("recomputed") == want.get("recomputed")
                    and r.get("charged_total") == want.get("charged_total") for r in recs)
        if not match:
            fail(f"refusal_record: no retained 409 record matches {want!r}; retained={recs!r}")
    if "level" in exp:
        notes.append(f"expect.level={exp['level']!r} (SHOULD-level)")
    return ("PASS" if not failures else "FAIL"), notes + failures

# ------------------------------------------------------------- schema validation
def load_schema():
    import jsonschema
    doc = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return doc, jsonschema


def validator_for(doc):
    from jsonschema import Draft202012Validator
    uri = doc.get("$schema", "")
    if "2020-12" not in uri:
        raise SystemExit(f"unexpected $schema URI: {uri!r} (expected draft 2020-12)")
    return Draft202012Validator


def schema_checks(results):
    doc, jsonschema = load_schema()
    V = validator_for(doc)
    conflict_schema = {"$schema": doc["$schema"], "$id": "urn:harness:complete-conflict",
                       "$defs": doc["$defs"], "$ref": "#/$defs/CompleteConflictError"}
    V.check_schema(conflict_schema)
    validator = V(conflict_schema)
    per_case = {}
    for r in results:
        body = r.get("body")
        if isinstance(body, dict) and body.get("code") in ("session_changed", "purchase_changed"):
            errors = sorted(validator.iter_errors(body), key=lambda e: list(e.absolute_path))
            per_case[r["id"]] = {"valid": not errors,
                                 "errors": [f"{list(e.absolute_path)}: {e.message}" for e in errors][:10]}
    negatives = [
        ("wrong type", {"type": "processing_error", "code": "session_changed",
                        "message": "x", "param": "$.expected_revision"}),
        ("missing param", {"type": "invalid_request", "code": "session_changed", "message": "x"}),
        ("wrong param for code", {"type": "invalid_request", "code": "purchase_changed",
                                  "message": "x", "param": "$.expected_revision"}),
    ]
    neg_out = []
    for label, body in negatives:
        errors = list(validator.iter_errors(body))
        neg_out.append({"label": label, "rejected": bool(errors),
                        "errors": [e.message for e in errors][:3]})
    oa = OPENAPI_PATH.read_text(encoding="utf-8", errors="replace")
    oa_parity = {
        "has_complete_conflict_oneof": "CompleteConflictError:" in oa and "oneOf:" in oa,
        "has_discriminator_code": "discriminator:" in oa and "propertyName: code" in oa,
        "mentions_both_branches": ("IdempotencyInFlightError" in oa and "ApprovalConflictError" in oa),
        "note": "OpenAPI mirrors the JSON Schema oneOf plus a code discriminator; "
                "discriminator is annotation-only for validation, and session_changed/purchase_changed "
                "share ApprovalConflictError, so the param consts still require the allOf checks.",
    }
    from importlib.metadata import version as _pkg_version
    return {"draft_uri": doc.get("$schema"), "validator": V.__name__,
            "jsonschema_version": _pkg_version("jsonschema"),
            "per_case_409": per_case, "negative_controls": neg_out, "openapi_parity": oa_parity}

def audit_6_9(results):
    rows = []
    for r in results:
        if r["actual"].get("code") != "session_changed":
            continue
        recs = r.get("refusals") or []
        changed_fields = []
        for rec in recs:
            changed_fields += [c.get("field") for c in (rec.get("extended_diagnostic") or {}).get("changes") or []]
        ext = recs[0].get("extended_diagnostic") if recs else {}
        minimal = recs[0].get("minimal_6_9") if recs else {}
        rows.append({"case": r["id"], "proposed": r["proposed"],
                     "minimal": minimal,
                     "minimal_expected_revision": minimal.get("expected_revision"),
                     "minimal_revision": minimal.get("revision"),
                     "extended_expected": ext.get("expected_revision"),
                     "extended_current": ext.get("current_revision"),
                     "changed_fields": changed_fields,
                     "minimal_can_say_why": False, "extended_can_say_why": bool(changed_fields),
                     "minimal_assessment": "No: identical approved==recomputed (same total/hash) and revisions alone do not name the moved term.",
                     "extended_assessment": ("Yes: " + ", ".join(changed_fields)) if changed_fields else "No: no changed-field list retained."})
    return rows


def ambiguities(cases):
    out = []
    by_id = {c["id"]: c for c in cases}
    a, b = by_id.get("7c-3ds-signalled-as-hold-not-decline"), by_id.get("7d-3ds-no-metadata-is-a-decline")
    if a and b:
        ia = {k: v for k, v in a.items() if k not in ("id", "expect", "status")}
        ib = {k: v for k, v in b.items() if k not in ("id", "expect", "status")}
        if ia.keys() == ib.keys() and all(ia[k] == ib[k] for k in ia if k != "issuer"):
            out.append("7c vs 7d inputs differ only in free-text `issuer` (metadata availability); "
                       "the hold/decline discriminator is prose, not structured data. Runner reads it generically.")
    missing_key = [c["id"] for c in cases if "idempotency_key" not in (c.get("complete") or {})]
    out.append(f"{len(missing_key)} cases carry no complete.idempotency_key ({', '.join(missing_key[:4])}, ...); "
               "idempotency is untestable there and the runner proceeds keyless.")
    out.append("expect.status includes prose forms ('decline (payment_declined or similar)', "
               "'refused as for an expired token', '4xx', 'decline'); judged generically.")
    out.append("expect uses `charged_total` throughout; no bare `charged` key appears in expect at ceb8ebc "
               "(8a refusal_record also uses charged_total). Runner accepts both spellings.")
    out.append("5a session-level `disclosures` maps to schema `$.line_items[0].disclosures` per expect.message_param.")
    out.append("5e stores seller under session[\"line_item_fields\"]; judged via diff to $.line_items[0].marketplace_seller_details.")
    out.append("4a/4c/4e expect has no `status` (only refused_by/charged_total); judged on refused_by + charge. "
               "seller_clock_offset_s threshold unpinned by vectors; harness uses 300s advisory threshold.")
    out.append("7i expect.level=SHOULD with status 'decline'; asserted as decline behaviour, flagged SHOULD-level.")
    return out

# ------------------------------------------------------------- reporting
def write_results_md(payload):
    lines = []
    lines.append("# PR #343 approved-completion conformance — cold run")
    lines.append("")
    lines.append(f"Target: `cleitonaugusto/agentic-commerce-protocol` @ `{TARGET_COMMIT}`")
    lines.append(f"Vectors: {payload['vector_count']} cases. Proposed (upstream `status: proposed`): "
                 f"{', '.join(payload['proposed_ids'])}.")
    lines.append(f"Schema draft: `{payload['schema']['draft_uri']}` via {payload['schema']['validator']} "
                 f"(jsonschema {payload['schema']['jsonschema_version']}).")
    lines.append("")
    lines.append("## Cases")
    lines.append("")
    lines.append("| Case | Proposed | Verdict | Notes |")
    lines.append("|---|---|---|---|")
    for c in payload["cases"]:
        notes = "; ".join(c["notes"]) if c["notes"] else "—"
        notes = notes.replace("|", "/")
        lines.append(f"| `{c['id']}` | {'yes' if c['proposed'] else 'no'} | {c['verdict']} | {notes} |")
    lines.append("")
    lines.append("## Schema validation (emitted 409 bodies vs $defs.CompleteConflictError)")
    lines.append("")
    per = payload["schema"]["per_case_409"]
    lines.append(f"Emitted 409 bodies checked: {len(per)}; valid: {sum(1 for v in per.values() if v['valid'])}; "
                 f"invalid: {sum(1 for v in per.values() if not v['valid'])}.")
    for cid, v in per.items():
        if not v["valid"]:
            lines.append(f"- INVALID `{cid}`: {'; '.join(v['errors'])}")
    lines.append("")
    lines.append("Negative controls (must all be rejected):")
    for n in payload["schema"]["negative_controls"]:
        lines.append(f"- {n['label']}: {'REJECTED' if n['rejected'] else 'ACCEPTED (FAIL)'}")
    lines.append("")
    lines.append(f"OpenAPI parity: oneOf present={payload['schema']['openapi_parity']['has_complete_conflict_oneof']}, "
                 f"code discriminator present={payload['schema']['openapi_parity']['has_discriminator_code']}. "
                 + payload["schema"]["openapi_parity"]["note"])
    lines.append("")
    lines.append("## §6.9 same-total refusal audit (409 session_changed)")
    lines.append("")
    lines.append("| Case | Minimal §6.9 can say why? | Extended can say why? | Changed field(s) |")
    lines.append("|---|---|---|---|")
    for row in payload["audit_6_9"]:
        lines.append(f"| `{row['case']}` | No | {'Yes' if row['extended_can_say_why'] else 'No'} | {', '.join(row['changed_fields']) or '—'} |")
    lines.append("")
    lines.append("Minimal = received approved_purchase + recomputed amount/currency/hash + code + charged:false; "
                 "for session_changed also expected_revision (if any) + held revision. "
                 "For same-total refusals approved==recomputed, so even with both revisions the minimal record "
                 "cannot identify the moved term. Extended adds the changed-field list.")
    lines.append("")
    lines.append("## Vector ambiguities")
    lines.append("")
    for a in payload["ambiguities"]:
        lines.append(f"- {a}")
    lines.append("")
    lines.append("## JCS self-test")
    lines.append("")
    jt = payload["jcs_self_test"]
    lines.append(f"- Published input hash match: {jt['published_input']['match']}")
    lines.append(f"- 6a UTF-8 JCS match: {jt['6a-two-items-jcs-hash']['match']}")
    lines.append(f"- 6b: UTF-8 JCS diverges from the escaped digest (expected): {jt['6b-two-items-escaped-hash']['utf8_diverges_from_6b']}")
    lines.append(f"- ASCII-escaped 6a digest equals 6b expected (diverges from 6a): {jt['ascii_escaped_matches_6b']}")
    lines.append("")
    (ROOT / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    vectors_doc = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
    cases = vectors_doc["cases"]
    jt = jcs_self_test(vectors_doc)
    results, judged = [], []
    for case in cases:
        r = run_case(case)
        verdict, notes = judge(case, r)
        r["verdict"], r["notes"] = verdict, notes
        r["expected"] = case.get("expect")
        results.append(r)
        judged.append({"id": case["id"], "proposed": case.get("status") == "proposed",
                       "verdict": verdict, "notes": notes})
    schema = schema_checks(results)
    audit = audit_6_9(results)
    amb = ambiguities(cases)
    payload = {
        "target_commit": TARGET_COMMIT,
        "vector_count": len(cases),
        "proposed_ids": [c["id"] for c in cases if c.get("status") == "proposed"],
        "jcs_self_test": jt,
        "cases": judged,
        "results": [{k: v for k, v in r.items()} for r in results],
        "schema": schema,
        "audit_6_9": audit,
        "ambiguities": amb,
    }
    (ROOT / "results.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_results_md(payload)
    npass = sum(1 for j in judged if j["verdict"] == "PASS")
    for j in judged:
        print(f"{j['verdict']:4} {j['id']}" + (" [proposed]" if j["proposed"] else ""))
        for n in j["notes"]:
            print(f"     - {n}")
    print(f"TOTAL {npass}/{len(judged)} PASS")
    print("SCHEMA 409 valid:", sum(1 for v in schema["per_case_409"].values() if v["valid"]),
          "/", len(schema["per_case_409"]))
    for n in schema["negative_controls"]:
        print(f"SCHEMA negative '{n['label']}': rejected={n['rejected']}")
    print(f"JCS published={jt['published_input']['match']} 6a_utf8={jt['6a-two-items-jcs-hash']['match']} "
          f"6b_utf8_diverges={jt['6b-two-items-escaped-hash']['utf8_diverges_from_6b']} "
          f"ascii==6b={jt['ascii_escaped_matches_6b']}")
    return 0 if npass == len(judged) else 1


if __name__ == "__main__":
    raise SystemExit(main())












