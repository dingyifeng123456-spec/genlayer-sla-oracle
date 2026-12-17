# GenLayer SLA Oracle

A standalone, reusable **Service Level Agreement (SLA) & Uptime Oracle Primitive** built for GenLayer Intelligent Contracts.

Protocols, DePIN networks, escrow contracts, and SLA rebate vaults often depend on off-chain service reliability (RPC nodes, indexers, API gateways) without wanting to trust a centralized cron bot. `SLAOracle` lets anyone trigger decentralized health probes and outage classifications backed by GenLayer validator consensus, exposing deterministic basis-point uptime metrics on-chain.

## How Consensus Is Used

`SLAOracle` combines two complementary GenLayer equivalence mechanisms:

1. **Deterministic Endpoint Probing (`gl.eq_principle.strict_eq` + `gl.nondet.web.get`)**
   - `probe_service(service_id)` fetches the registered HTTP(S) endpoint, verifies a `2xx` status code, and optionally checks for a case-insensitive `expected_keyword` in the response payload.
   - Validators must reach **strict agreement** (`"HEALTHY"` or `"UNHEALTHY"`) before any uptime counters or breach streaks mutate.
2. **Incident Classification (`gl.eq_principle.prompt_non_comparative` + `gl.nondet.web.render`)**
   - When a service enters `DEGRADED` or `BREACHED`, `classify_incident(service_id, status_page_url)` renders the live status page and asks the leader LLM to classify the incident into a strict 4-value enum (`MAJOR_OUTAGE`, `PARTIAL_OUTAGE`, `MAINTENANCE`, `OPERATIONAL`) plus a concise factual summary (`<= 160` chars).
   - Validators independently verify that the leader's JSON output conforms to the schema and matches the rendered status page text.

## State Machine & Storage Design

```text
  HEALTHY ──(probe fails < streak)──▶ DEGRADED ──(streak >= min_breach_streak)──▶ BREACHED
     ▲                                    │                                           │
     └──────────(probe succeeds)──────────┴───────────────▶ RECOVERED ◀───────────────┘
```

- **Persistent Types**: Uses GenLayer storage primitives (`TreeMap[str, ServiceConfig]`, `DynArray[str]`, `DynArray[IncidentRecord]`, `u256`, `Address`) with `@allow_storage` dataclasses.
- **Bounded Incident Log**: Retains the latest `50` incident records to avoid unbounded storage growth.
- **Downstream Read Interface (`@gl.public.view`):**
  - `get_uptime_bps(service_id) -> int` (`0..10000`, basis points)
  - `is_sla_breached(service_id) -> bool`
  - `get_service_status(service_id) -> dict`
  - `get_incident_history(service_id) -> list[dict]`
  - `list_services() -> list[str]`

## Running Tests

Offline unit tests mock the `genlayer` runtime to verify state transitions, basis-point math, incident classification parsing, access control, and input validation:

```bash
python3 -m unittest discover -s tests -v
```

## Deploying to GenLayer Studio

1. Open [GenLayer Studio](https://studio.genlayer.com/) (or use the `genlayer` CLI).
2. Load `contracts/sla_oracle.py`.
3. Deploy with constructor arguments `(min_breach_streak=3, target_uptime_bps=9900)`.
4. Call `register_service("my-rpc", "https://rpc.example.com/health", "ok")` and `probe_service("my-rpc")`.

## Live Studio Deployment

- **Network:** GenLayer Studio (`v0.123.9`, Full Consensus)
- **Contract Address:** `0xc5636D0cD338418D60Ff4280964c1065056D7063`
- **Explorer:** https://explorer-studio.genlayer.com/address/0xc5636D0cD338418D60Ff4280964c1065056D7063
- **Deploy Tx:** `0x99c029552cd99841068f2366f756d8b8071944cc4933fee930027b58cf5bebe3`
- **Verified Calls:**
  - `register_service("example-org", "https://example.org", "Example Domain")`: `0x83b0390424b9e80fb3c8574f99765cf6680d10a47534671bb00de71dbcfebf73`
  - `probe_service("example-org")`: `0xcd41d7dc314383d4f2c7ab2828da64a81d2528d859a0e10dcef1210417f227a9` (`status: HEALTHY`, `uptime_bps: 10000`)

## Limitations

- Probe consensus uses `strict_eq` over live HTTP endpoints; flaky endpoints that oscillate mid-consensus round can cause validator disagreement and transaction rollback.
- Incident classification expects a publicly reachable status page URL returning non-empty rendered text.
