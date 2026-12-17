import importlib.util
import pathlib
import sys
import types
import unittest


def _install_genlayer_stub():
    """Install a lightweight genlayer SDK stub for offline contract unit tests."""
    mod = types.ModuleType("genlayer")

    class Address:
        def __init__(self, hex_addr: str):
            self.as_hex = hex_addr.lower()

        def __eq__(self, other):
            return isinstance(other, Address) and self.as_hex == other.as_hex

        def __hash__(self):
            return hash(self.as_hex)

        def __str__(self):
            return self.as_hex

    class u256(int):
        def __new__(cls, value=0):
            iv = int(value)
            if iv < 0:
                raise ValueError("u256 cannot be negative")
            return super().__new__(cls, iv)

    class DynArray(list):
        def __new__(cls, *args, **kwargs):
            raise TypeError("this class can't be instantiated by user")

        @classmethod
        def _allocate(cls):
            return list.__new__(cls)

        def __class_getitem__(cls, item):
            return cls

    class TreeMap(dict):
        def __new__(cls, *args, **kwargs):
            raise TypeError("this class can't be instantiated by user")

        @classmethod
        def _allocate(cls):
            return dict.__new__(cls)

        def __class_getitem__(cls, item):
            return cls

    class _BaseContract:
        def __new__(cls, *args, **kwargs):
            inst = super().__new__(cls)
            for name, ann in getattr(cls, "__annotations__", {}).items():
                ann_str = str(ann)
                if "DynArray" in ann_str:
                    setattr(inst, name, DynArray._allocate())
                elif "TreeMap" in ann_str:
                    setattr(inst, name, TreeMap._allocate())
            return inst

    def allow_storage(cls):
        return cls

    class _Message:
        sender_address = Address("0x1111111111111111111111111111111111111111")

    class _WebResponse:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body

    class _Web:
        def __init__(self):
            self.get_handler = lambda url: _WebResponse(200, b'{"status":"ok"}')
            self.render_handler = lambda url, mode="text": "All systems operational"

        def get(self, url: str):
            return self.get_handler(url)

        def render(self, url: str, mode: str = "text"):
            return self.render_handler(url, mode=mode)

    class _Nondet:
        def __init__(self):
            self.web = _Web()

    class _EqPrinciple:
        def __init__(self):
            self.non_comparative_handler = (
                lambda fn, task, criteria: '{"severity":"MAJOR_OUTAGE","summary":"Primary RPC down"}'
            )

        def strict_eq(self, fn):
            return fn()

        def prompt_non_comparative(self, fn, task: str, criteria: str):
            _ = fn()
            return self.non_comparative_handler(fn, task, criteria)

    class _Public:
        @staticmethod
        def write(fn):
            return fn

        @staticmethod
        def view(fn):
            return fn

    class _GL:
        Contract = _BaseContract
        message = _Message()
        nondet = _Nondet()
        eq_principle = _EqPrinciple()
        public = _Public()

    mod.Address = Address
    mod.u256 = u256
    mod.DynArray = DynArray
    mod.TreeMap = TreeMap
    mod.allow_storage = allow_storage
    mod.gl = _GL()
    sys.modules["genlayer"] = mod
    return mod


def _load_contract_module():
    stub = _install_genlayer_stub()
    contract_path = pathlib.Path(__file__).resolve().parents[1] / "contracts" / "sla_oracle.py"
    spec = importlib.util.spec_from_file_location("sla_oracle", contract_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, stub


class TestSLAOracle(unittest.TestCase):
    def setUp(self):
        self.mod, self.gl_mod = _load_contract_module()
        self.owner = self.gl_mod.Address("0x1111111111111111111111111111111111111111")
        self.other = self.gl_mod.Address("0x2222222222222222222222222222222222222222")
        self.gl_mod.gl.message.sender_address = self.owner
        self.oracle = self.mod.SLAOracle(min_breach_streak=2, target_uptime_bps=9500)

    def test_register_and_healthy_probe(self):
        self.oracle.register_service("rpc-main", "https://rpc.example.com/health", "ok")
        self.assertEqual(self.oracle.list_services(), ["rpc-main"])
        self.assertEqual(self.oracle.get_uptime_bps("rpc-main"), 10000)

        self.gl_mod.gl.nondet.web.get_handler = (
            lambda url: types.SimpleNamespace(status=200, body=b'{"status": "OK"}')
        )
        status = self.oracle.probe_service("rpc-main")
        self.assertEqual(status, "HEALTHY")
        info = self.oracle.get_service_status("rpc-main")
        self.assertEqual(info["total_probes"], 1)
        self.assertEqual(info["healthy_probes"], 1)
        self.assertEqual(info["uptime_bps"], 10000)
        self.assertTrue(info["meets_sla_target"])
        self.assertFalse(self.oracle.is_sla_breached("rpc-main"))

    def test_degraded_breached_classified_and_recovered(self):
        self.oracle.register_service("indexer", "https://idx.example.com/status", "synced")

        # 1st failure -> DEGRADED (missing keyword despite 200)
        self.gl_mod.gl.nondet.web.get_handler = (
            lambda url: types.SimpleNamespace(status=200, body=b'{"state": "lagging"}')
        )
        self.assertEqual(self.oracle.probe_service("indexer"), "DEGRADED")
        self.assertFalse(self.oracle.is_sla_breached("indexer"))

        # 2nd consecutive failure -> BREACHED (HTTP 503)
        self.gl_mod.gl.nondet.web.get_handler = (
            lambda url: types.SimpleNamespace(status=503, body=b"Service Unavailable")
        )
        self.assertEqual(self.oracle.probe_service("indexer"), "BREACHED")
        self.assertTrue(self.oracle.is_sla_breached("indexer"))
        self.assertEqual(self.oracle.get_service_status("indexer")["breach_count"], 1)

        # Classify incident from status page (with code fences stripped)
        self.gl_mod.gl.nondet.web.render_handler = (
            lambda url, mode="text": "Incident: Indexer database unavailable across EU region."
        )
        self.gl_mod.gl.eq_principle.non_comparative_handler = (
            lambda fn, task, criteria: '```json\n{"severity": "MAJOR_OUTAGE", "summary": "EU indexer DB unavailable"}\n```'
        )
        sev = self.oracle.classify_incident("indexer", "https://status.example.com")
        self.assertEqual(sev, "MAJOR_OUTAGE")

        # Next healthy probe -> RECOVERED
        self.gl_mod.gl.nondet.web.get_handler = (
            lambda url: types.SimpleNamespace(status=200, body=b'{"state": "synced"}')
        )
        self.assertEqual(self.oracle.probe_service("indexer"), "RECOVERED")
        info = self.oracle.get_service_status("indexer")
        self.assertEqual(info["consecutive_failures"], 0)
        self.assertEqual(info["uptime_bps"], 3333)
        self.assertFalse(info["meets_sla_target"])
        history = self.oracle.get_incident_history("indexer")
        self.assertEqual([h["event_type"] for h in history], ["BREACHED", "MAJOR_OUTAGE", "RECOVERED"])

    def test_access_control_and_validation(self):
        self.oracle.register_service("api-1", "https://api.example.com/health")

        with self.assertRaises(ValueError):
            self.oracle.register_service("api-1", "https://api.example.com/health")

        with self.assertRaises(ValueError):
            self.oracle.register_service("bad id!", "https://api.example.com/health")

        with self.assertRaises(ValueError):
            self.oracle.register_service("api-2", "ftp://api.example.com/health")

        self.gl_mod.gl.message.sender_address = self.other
        with self.assertRaises(PermissionError):
            self.oracle.set_sla_thresholds(5, 9800)

        with self.assertRaises(PermissionError):
            self.oracle.update_service("api-1", "https://evil.example.com", "", False)

        # Contract owner can pause and update
        self.gl_mod.gl.message.sender_address = self.owner
        self.oracle.update_service("api-1", "https://api.example.com/v2/health", "ok", False)
        with self.assertRaises(ValueError):
            self.oracle.probe_service("api-1")

    def test_classify_incident_criteria_requires_severity_to_match_status_text(self):
        self.oracle.register_service("rpc-check", "https://rpc.example.com/health", "ok")
        self.gl_mod.gl.nondet.web.get_handler = (
            lambda url: types.SimpleNamespace(status=503, body=b"Down")
        )
        self.assertEqual(self.oracle.probe_service("rpc-check"), "DEGRADED")

        captured = {}

        def capture_handler(fn, task, criteria):
            captured["context"] = fn()
            captured["task"] = task
            captured["criteria"] = criteria
            return '{"severity": "OPERATIONAL", "summary": "Status page reports all systems operational."}'

        self.gl_mod.gl.nondet.web.render_handler = (
            lambda url, mode="text": "All systems are operational."
        )
        self.gl_mod.gl.eq_principle.non_comparative_handler = capture_handler

        sev = self.oracle.classify_incident("rpc-check", "https://status.example.com")
        self.assertEqual(sev, "OPERATIONAL")
        self.assertIn("all systems are operational", captured["context"].lower())
        self.assertIn("severity", captured["criteria"].lower())
        self.assertIn("must accurately match", captured["criteria"].lower())
        self.assertIn("must be operational", captured["criteria"].lower())
        self.assertIn("major_outage", captured["criteria"].lower())


if __name__ == "__main__":
    unittest.main()
