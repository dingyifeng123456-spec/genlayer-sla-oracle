# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
from dataclasses import dataclass
import json
import typing
from genlayer import *


ALLOWED_SEVERITIES = ("MAJOR_OUTAGE", "PARTIAL_OUTAGE", "MAINTENANCE", "OPERATIONAL")
MAX_INCIDENT_HISTORY = 50
DEFAULT_BREACH_STREAK = 3
DEFAULT_TARGET_UPTIME_BPS = 9900


@allow_storage
@dataclass
class ServiceConfig:
    service_id: str
    owner: Address
    endpoint_url: str
    expected_keyword: str
    status: str
    total_probes: u256
    healthy_probes: u256
    degraded_probes: u256
    consecutive_failures: u256
    breach_count: u256
    last_incident_category: str
    last_incident_summary: str
    active: bool


@allow_storage
@dataclass
class IncidentRecord:
    service_id: str
    probe_index: u256
    event_type: str
    details: str


def _validate_service_id(service_id: str) -> str:
    cleaned = service_id.strip()
    if not cleaned or len(cleaned) > 64:
        raise ValueError("service_id must be 1..64 characters")
    for ch in cleaned:
        if not (ch.isalnum() or ch in ("-", "_", ".")):
            raise ValueError("service_id contains invalid characters")
    return cleaned


def _validate_http_url(url: str) -> str:
    cleaned = url.strip()
    if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
        raise ValueError("URL must start with https:// or http://")
    if len(cleaned) > 512 or any(c.isspace() for c in cleaned):
        raise ValueError("URL is invalid or too long")
    return cleaned


def _strip_code_fences(raw: str) -> str:
    text = raw.strip()
    fence = "```"
    if text.startswith(fence):
        lines = text.splitlines()
        if lines and lines[0].startswith(fence):
            lines = lines[1:]
        if lines and lines[-1].strip() == fence:
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


class SLAOracle(gl.Contract):
    """Decentralized SLA & uptime oracle primitive using GenLayer web + LLM consensus."""

    owner: Address
    min_breach_streak: u256
    target_uptime_bps: u256
    incident_cursor: u256
    service_ids: DynArray[str]
    services: TreeMap[str, ServiceConfig]
    incidents: DynArray[IncidentRecord]

    def __init__(self, min_breach_streak: int = 3, target_uptime_bps: int = 9900):
        streak = DEFAULT_BREACH_STREAK if min_breach_streak == 0 else min_breach_streak
        target = DEFAULT_TARGET_UPTIME_BPS if target_uptime_bps == 0 else target_uptime_bps
        if streak < 1 or streak > 100:
            raise ValueError("min_breach_streak must be between 1 and 100")
        if target < 1 or target > 10000:
            raise ValueError("target_uptime_bps must be between 1 and 10000")
        self.owner = gl.message.sender_address
        self.min_breach_streak = u256(streak)
        self.target_uptime_bps = u256(target)
        self.incident_cursor = u256(0)

    @gl.public.write
    def set_sla_thresholds(self, min_breach_streak: int, target_uptime_bps: int) -> None:
        if gl.message.sender_address != self.owner:
            raise PermissionError("Only contract owner can update SLA thresholds")
        if min_breach_streak < 1 or min_breach_streak > 100:
            raise ValueError("min_breach_streak must be between 1 and 100")
        if target_uptime_bps < 1 or target_uptime_bps > 10000:
            raise ValueError("target_uptime_bps must be between 1 and 10000")
        self.min_breach_streak = u256(min_breach_streak)
        self.target_uptime_bps = u256(target_uptime_bps)

    @gl.public.write
    def register_service(
        self,
        service_id: str,
        endpoint_url: str,
        expected_keyword: str = "",
    ) -> None:
        sid = _validate_service_id(service_id)
        url = _validate_http_url(endpoint_url)
        keyword = expected_keyword.strip()
        if len(keyword) > 128:
            raise ValueError("expected_keyword must be <= 128 characters")
        if sid in self.services:
            raise ValueError(f"Service '{sid}' is already registered")

        cfg = ServiceConfig(
            service_id=sid,
            owner=gl.message.sender_address,
            endpoint_url=url,
            expected_keyword=keyword,
            status="HEALTHY",
            total_probes=u256(0),
            healthy_probes=u256(0),
            degraded_probes=u256(0),
            consecutive_failures=u256(0),
            breach_count=u256(0),
            last_incident_category="NONE",
            last_incident_summary="",
            active=True,
        )
        self.services[sid] = cfg
        self.service_ids.append(sid)

    @gl.public.write
    def update_service(
        self,
        service_id: str,
        endpoint_url: str,
        expected_keyword: str,
        active: bool,
    ) -> None:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        svc = self.services[sid]
        sender = gl.message.sender_address
        if sender != svc.owner and sender != self.owner:
            raise PermissionError("Only service owner or contract owner can update service")

        svc.endpoint_url = _validate_http_url(endpoint_url)
        keyword = expected_keyword.strip()
        if len(keyword) > 128:
            raise ValueError("expected_keyword must be <= 128 characters")
        svc.expected_keyword = keyword
        svc.active = active
        self.services[sid] = svc

    @gl.public.write
    def probe_service(self, service_id: str) -> str:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        svc = self.services[sid]
        if not svc.active:
            raise ValueError(f"Service '{sid}' is paused")

        target_url = svc.endpoint_url
        keyword = svc.expected_keyword

        def check_endpoint() -> str:
            resp = gl.nondet.web.get(target_url)
            status_ok = 200 <= int(resp.status) < 300
            if not status_ok:
                return "UNHEALTHY"
            if keyword:
                body_text = resp.body.decode("utf-8", errors="replace").lower()
                if keyword.lower() not in body_text:
                    return "UNHEALTHY"
            return "HEALTHY"

        outcome = gl.eq_principle.strict_eq(check_endpoint)
        if outcome not in ("HEALTHY", "UNHEALTHY"):
            raise ValueError(f"Unexpected consensus probe outcome: {outcome}")

        total = int(svc.total_probes) + 1
        svc.total_probes = u256(total)

        if outcome == "HEALTHY":
            svc.healthy_probes = u256(int(svc.healthy_probes) + 1)
            prev_status = svc.status
            svc.consecutive_failures = u256(0)
            svc.status = "RECOVERED" if prev_status in ("DEGRADED", "BREACHED") else "HEALTHY"
            if prev_status in ("DEGRADED", "BREACHED"):
                self._append_incident(sid, total, "RECOVERED", "Endpoint returned healthy")
        else:
            svc.degraded_probes = u256(int(svc.degraded_probes) + 1)
            streak = int(svc.consecutive_failures) + 1
            svc.consecutive_failures = u256(streak)
            if streak >= int(self.min_breach_streak):
                if svc.status != "BREACHED":
                    svc.breach_count = u256(int(svc.breach_count) + 1)
                    self._append_incident(sid, total, "BREACHED", f"Consecutive failures reached {streak}")
                svc.status = "BREACHED"
            else:
                svc.status = "DEGRADED"

        self.services[sid] = svc
        return svc.status

    @gl.public.write
    def classify_incident(self, service_id: str, status_page_url: str) -> str:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        svc = self.services[sid]
        if svc.status not in ("DEGRADED", "BREACHED"):
            raise ValueError("Incident classification is only allowed when service is DEGRADED or BREACHED")

        page_url = _validate_http_url(status_page_url)

        def fetch_status_context() -> str:
            rendered = gl.nondet.web.render(page_url, mode="text")
            snippet = rendered.strip()[:3000]
            if not snippet:
                raise ValueError("Status page returned empty content")
            return snippet

        task_prompt = (
            "Read the provided service status page text and classify the operational state reported on that status page. "
            "Base 'severity' strictly on the provided status page text (not external assumptions):\n"
            "- OPERATIONAL: status text says all systems are operational / normal / no active incident.\n"
            "- MAINTENANCE: status text reports scheduled or active maintenance.\n"
            "- PARTIAL_OUTAGE: status text reports degraded performance or partial outage.\n"
            "- MAJOR_OUTAGE: status text reports a major or widespread outage / service down.\n"
            "Respond ONLY with valid JSON matching: "
            '{"severity": "MAJOR_OUTAGE" | "PARTIAL_OUTAGE" | "MAINTENANCE" | "OPERATIONAL", '
            '"summary": "<concise factual summary under 160 characters>"}.'
        )
        criteria_prompt = (
            "- Response must be valid JSON with keys 'severity' and 'summary'.\n"
            "- 'severity' must be one of MAJOR_OUTAGE, PARTIAL_OUTAGE, MAINTENANCE, OPERATIONAL.\n"
            "- 'severity' MUST accurately match the operational state described in the provided status text "
            "(if the status text says all systems are operational with no incident, 'severity' MUST be OPERATIONAL "
            "and MUST be rejected if it is MAJOR_OUTAGE, PARTIAL_OUTAGE, or MAINTENANCE; MAJOR_OUTAGE requires text indicating a major/widespread outage; "
            "PARTIAL_OUTAGE requires text indicating degraded/partial service disruption; MAINTENANCE requires text indicating scheduled or active maintenance).\n"
            "- 'summary' must be concise (<= 160 chars), non-empty, and factually consistent with both the provided status text and the chosen 'severity'."
        )

        raw_classification = gl.eq_principle.prompt_non_comparative(
            fetch_status_context,
            task=task_prompt,
            criteria=criteria_prompt,
        )

        parsed = json.loads(_strip_code_fences(raw_classification))
        severity = str(parsed.get("severity", "")).strip().upper()
        summary = str(parsed.get("summary", "")).strip()[:160]
        if severity not in ALLOWED_SEVERITIES:
            raise ValueError(f"Invalid classified severity: {severity}")
        if not summary:
            raise ValueError("Classification summary must not be empty")

        svc.last_incident_category = severity
        svc.last_incident_summary = summary
        self.services[sid] = svc
        self._append_incident(sid, int(svc.total_probes), severity, summary)
        return severity

    def _append_incident(self, service_id: str, probe_index: int, event_type: str, details: str) -> None:
        record = IncidentRecord(
            service_id=service_id,
            probe_index=u256(probe_index),
            event_type=event_type,
            details=details,
        )
        if len(self.incidents) < MAX_INCIDENT_HISTORY:
            self.incidents.append(record)
            return
        # Ring-buffer overwrite to keep storage bounded without re-instantiating DynArray.
        slot = int(self.incident_cursor) % MAX_INCIDENT_HISTORY
        self.incidents[slot] = record
        self.incident_cursor = u256((slot + 1) % MAX_INCIDENT_HISTORY)

    @gl.public.view
    def get_uptime_bps(self, service_id: str) -> int:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        svc = self.services[sid]
        total = int(svc.total_probes)
        if total == 0:
            return 10000
        return (int(svc.healthy_probes) * 10000) // total

    @gl.public.view
    def is_sla_breached(self, service_id: str) -> bool:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        svc = self.services[sid]
        if svc.status == "BREACHED":
            return True
        total = int(svc.total_probes)
        if total < int(self.min_breach_streak):
            return False
        uptime = (int(svc.healthy_probes) * 10000) // total
        return uptime < int(self.target_uptime_bps)

    @gl.public.view
    def get_service_status(self, service_id: str) -> dict[str, typing.Any]:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        svc = self.services[sid]
        total = int(svc.total_probes)
        uptime_bps = 10000 if total == 0 else (int(svc.healthy_probes) * 10000) // total
        return {
            "service_id": svc.service_id,
            "owner": str(svc.owner),
            "endpoint_url": svc.endpoint_url,
            "expected_keyword": svc.expected_keyword,
            "status": svc.status,
            "active": svc.active,
            "total_probes": total,
            "healthy_probes": int(svc.healthy_probes),
            "degraded_probes": int(svc.degraded_probes),
            "consecutive_failures": int(svc.consecutive_failures),
            "breach_count": int(svc.breach_count),
            "uptime_bps": uptime_bps,
            "meets_sla_target": uptime_bps >= int(self.target_uptime_bps),
            "last_incident_category": svc.last_incident_category,
            "last_incident_summary": svc.last_incident_summary,
        }

    @gl.public.view
    def get_incident_history(self, service_id: str) -> list[dict[str, typing.Any]]:
        sid = _validate_service_id(service_id)
        if sid not in self.services:
            raise ValueError(f"Unknown service '{sid}'")
        results = []
        for i in range(len(self.incidents)):
            rec = self.incidents[i]
            if rec.service_id == sid:
                results.append(
                    {
                        "service_id": rec.service_id,
                        "probe_index": int(rec.probe_index),
                        "event_type": rec.event_type,
                        "details": rec.details,
                    }
                )
        return results

    @gl.public.view
    def list_services(self) -> list[str]:
        return [self.service_ids[i] for i in range(len(self.service_ids))]
