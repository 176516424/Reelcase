"""v0.28.0 离线授权签名校验、分层门禁与持久化回归测试。"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

import bridge
from reelcase import licensing


class OfflineLicensingTest(unittest.TestCase):
    def test_issue_verify_save_and_clear_roundtrip(self):
        now = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)
        token = licensing.issue_license(
            holder="Acme Engineering",
            tier="team",
            seats=12,
            days=90,
            email="dev@acme.invalid",
            now=now,
        )
        self.assertTrue(token.startswith("REELCASE1."))

        res = licensing.verify_license(token, now=now)
        self.assertTrue(res["valid"])
        self.assertEqual(res["tier"], "team")
        self.assertEqual(res["seats"], 12)
        self.assertEqual(res["holder"], "Acme Engineering")
        self.assertGreaterEqual(res["days_remaining"], 89)

        # Tampered token must be rejected
        tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        bad = licensing.verify_license(tampered, now=now)
        self.assertFalse(bad["valid"])
        self.assertEqual(bad["tier"], "community")
        self.assertEqual(bad["reason"], "invalid_signature")

        # Expired token must downgrade to community
        expired = licensing.verify_license(token, now=now + dt.timedelta(days=120))
        self.assertFalse(expired["valid"])
        self.assertEqual(expired["reason"], "expired")
        self.assertEqual(expired["tier"], "community")

    def test_env_and_file_persistence_and_entitlements(self):
        token = licensing.issue_license(holder="Solo Pro", tier="pro", days=365)
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = pathlib.Path(tmp)
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home):
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("REELCASE_LICENSE_KEY", None)
                    os.environ.pop("REELCASE_ENFORCE_LICENSE", None)

                    # v0.28.0 全开放：无授权、甚至显式 enforce=True 也不拦截。
                    default_ent = licensing.check_entitlement("dashboard", enforce=True)
                    self.assertTrue(default_ent["allowed"])
                    self.assertFalse(default_ent["entitled"])
                    self.assertFalse(default_ent["strict"])
                    self.assertEqual(default_ent["current_tier"], "community")

                    saved = licensing.save_license(token)
                    self.assertTrue(saved["valid"])
                    self.assertTrue((fake_home / ".reelcase" / "license.json").is_file())

                    pro_ent = licensing.check_entitlement("dashboard", enforce=True)
                    self.assertTrue(pro_ent["allowed"])
                    self.assertTrue(pro_ent["entitled"])

                    team_ent = licensing.check_entitlement("team_seats", enforce=True)
                    self.assertTrue(team_ent["allowed"])
                    self.assertFalse(team_ent["entitled"])

                    self.assertTrue(licensing.clear_license())
                    self.assertFalse(licensing.load_active_license()["valid"])

    def test_open_access_is_unconditional_and_no_production_gate(self):
        # 全开放是 v0.28.0 的硬约束：所有特性、任何环境变量下 allowed 恒 True。
        with mock.patch.dict(os.environ, {"REELCASE_ENFORCE_LICENSE": "1"}, clear=False):
            for feature in (list(licensing.PRO_FEATURES) + ["unknown_feature"]):
                res = licensing.check_entitlement(feature)
                self.assertTrue(res["allowed"], f"{feature} 不应被门禁拦截")
                self.assertFalse(res["strict"])

        # 生产代码不得出现 check_entitlement 调用；只允许 licensing.py 自身定义。
        root = pathlib.Path(__file__).resolve().parent.parent
        sources = list((root / "reelcase").rglob("*.py")) + [root / "bridge.py", root / "extension.js"]
        sources += list((root / "ui").glob("*.js"))
        call_sites = []
        for src in sources:
            for lineno, line in enumerate(src.read_text(encoding="utf-8").splitlines(), 1):
                if "check_entitlement(" in line and not line.lstrip().startswith("def "):
                    call_sites.append(f"{src.relative_to(root)}:{lineno}")
        self.assertEqual(call_sites, [], f"发现生产门禁调用：{call_sites}")

    def test_malformed_and_non_ascii_tokens_never_raise(self):
        # 授权码来自用户粘贴；非 ASCII payload 段曾在 encode("ascii") 处
        # 抛 UnicodeEncodeError，导致 IDE 的 license_status / 激活直接失败。
        for token in ("REELCASE1.é.sig", "REELCASE1.中文.AAAA", "REELCASE1.🎉.AAAA"):
            res = licensing.verify_license(token)
            self.assertFalse(res["valid"])
            self.assertEqual(res["tier"], "community")
            self.assertIn(res["reason"], ("corrupted_payload", "invalid_signature"))
        with mock.patch.dict(os.environ, {"REELCASE_LICENSE_KEY": "REELCASE1.中文.AAAA"}, clear=False):
            status = licensing.load_active_license()
            self.assertFalse(status["valid"])
            self.assertEqual(status["source"], "env")

        # 签名有效但 seats 字段损坏时也必须降级为 1，而不是抛 ValueError。
        expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload_b64 = licensing._b64url_encode(json.dumps(
            {"tier": "pro", "holder": "CI", "seats": "many", "expires_at": expires},
            separators=(",", ":"), sort_keys=True,
        ).encode("utf-8"))
        sig = hmac.new(licensing._signing_secret(None), payload_b64.encode("ascii"), hashlib.sha256).digest()
        res = licensing.verify_license(licensing.TOKEN_PREFIX + payload_b64 + "." + licensing._b64url_encode(sig))
        self.assertTrue(res["valid"])
        self.assertEqual(res["seats"], 1)

    def test_bridge_license_handlers_registered(self):
        self.assertIn("license_status", bridge.HANDLERS)
        self.assertIn("license_activate", bridge.HANDLERS)
        self.assertIn("license_deactivate", bridge.HANDLERS)
        with mock.patch.dict(os.environ, {"REELCASE_LICENSE_KEY": licensing.issue_license(holder="CI", tier="pro")}):
            status = bridge.HANDLERS["license_status"]({})
            self.assertTrue(status["ok"])
            self.assertTrue(status["valid"])
            self.assertEqual(status["tier"], "pro")


if __name__ == "__main__":
    unittest.main()
