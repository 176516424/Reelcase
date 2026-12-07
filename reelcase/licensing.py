"""Reelcase 离线授权校验与 Open-Core 能力分层引擎（v0.28.0）。

v0.28.0 全开放：本模块仅生成/展示授权状态，不拦截任何功能，
不需要密码、签名密钥或授权激活。

纯 Python 标准库实现，不发起任何联网校验请求，支持内网/离线团队部署：
- 令牌格式：``REELCASE1.<payload_b64url>.<sig_b64url>``（HMAC-SHA256 签名）
- 持久化位置：``~/.reelcase/license.json``（``0600`` 权限），或环境变量 ``REELCASE_LICENSE_KEY``
- CLI 工具：``python -m reelcase.licensing issue`` / ``verify``
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path
from typing import Any

from reelcase.blackbox.atomic_io import atomic_write_text

TOKEN_PREFIX = "REELCASE1."
DEFAULT_SIGNING_SECRET = "reelcase-open-core-v1-offline-verify"
TIER_ORDER = {"community": 0, "pro": 1, "team": 2}
PRO_FEATURES = {
    "dashboard": "pro",
    "mutate_refine": "pro",
    "pr_gate": "pro",
    "audit_export": "pro",
    "team_seats": "team",
}


def license_file_path() -> Path:
    return Path.home() / ".reelcase" / "license.json"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - (len(text) % 4)) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _signing_secret(secret: str | None = None) -> bytes:
    raw = secret or os.environ.get("REELCASE_LICENSE_SECRET") or DEFAULT_SIGNING_SECRET
    return raw.encode("utf-8")


def _parse_iso_utc(value: str) -> dt.datetime:
    norm = value.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def issue_license(
    *,
    holder: str,
    tier: str = "pro",
    seats: int = 1,
    days: int = 365,
    email: str = "",
    secret: str | None = None,
    now: dt.datetime | None = None,
) -> str:
    """签发离线授权码（供发卡 CLI / 内部集成使用）。"""
    tier_norm = tier.strip().lower()
    if tier_norm not in ("pro", "team"):
        raise ValueError(f"不支持的授权级别: {tier}")
    if not holder or not holder.strip():
        raise ValueError("holder 不能为空")
    now_utc = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    expires_utc = now_utc + dt.timedelta(days=max(1, int(days)))
    payload = {
        "holder": holder.strip(),
        "email": email.strip(),
        "tier": tier_norm,
        "seats": max(1, int(seats)),
        "issued_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at": expires_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = hmac.new(_signing_secret(secret), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{TOKEN_PREFIX}{payload_b64}.{_b64url_encode(sig)}"


def verify_license(
    token: str,
    *,
    secret: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """离线校验授权码签名与有效期，永不联网、永不抛未捕获异常。"""
    raw = (token or "").strip()
    if not raw:
        return {"valid": False, "tier": "community", "reason": "empty_token"}
    if not raw.startswith(TOKEN_PREFIX):
        return {"valid": False, "tier": "community", "reason": "invalid_prefix"}
    body = raw[len(TOKEN_PREFIX):]
    parts = body.split(".")
    if len(parts) != 2:
        return {"valid": False, "tier": "community", "reason": "malformed_token"}

    payload_b64, sig_b64 = parts
    try:
        # payload 段来自用户粘贴文本：非 ASCII 字符会在 encode("ascii") 处抛
        # UnicodeEncodeError，必须和后续解码一起兜住，履行「永不抛异常」承诺。
        expected_sig = hmac.new(_signing_secret(secret), payload_b64.encode("ascii"), hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(actual_sig, expected_sig):
            return {"valid": False, "tier": "community", "reason": "invalid_signature"}
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {"valid": False, "tier": "community", "reason": "corrupted_payload"}

    tier = str(payload.get("tier") or "community").lower()
    if tier not in ("pro", "team"):
        return {"valid": False, "tier": "community", "reason": "unknown_tier"}

    now_utc = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    expires_raw = str(payload.get("expires_at") or "")
    try:
        expires_utc = _parse_iso_utc(expires_raw)
    except Exception:  # noqa: BLE001
        return {"valid": False, "tier": "community", "reason": "invalid_expiry"}

    remaining_days = (expires_utc - now_utc).days
    if expires_utc < now_utc:
        return {
            "valid": False,
            "tier": "community",
            "expired_tier": tier,
            "holder": payload.get("holder", ""),
            "expires_at": expires_raw,
        "days_remaining": remaining_days,
        "reason": "expired",
    }

    try:
        seats = int(payload.get("seats") or 1)
    except (TypeError, ValueError):
        seats = 1

    return {
        "valid": True,
        "tier": tier,
        "holder": payload.get("holder", ""),
        "email": payload.get("email", ""),
        "seats": seats,
        "issued_at": payload.get("issued_at", ""),
        "expires_at": expires_raw,
        "days_remaining": max(0, remaining_days),
        "reason": "ok",
    }


def load_active_license(*, secret: str | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    """读取当前生效授权（环境变量 REELCASE_LICENSE_KEY 优先，其次 ~/.reelcase/license.json）。"""
    env_key = os.environ.get("REELCASE_LICENSE_KEY", "").strip()
    if env_key:
        info = verify_license(env_key, secret=secret, now=now)
        info["source"] = "env"
        return info

    lic_path = license_file_path()
    if lic_path.is_file():
        try:
            data = json.loads(lic_path.read_text(encoding="utf-8"))
            token = str(data.get("token") or "")
            info = verify_license(token, secret=secret, now=now)
            info["source"] = str(lic_path)
            return info
        except Exception:  # noqa: BLE001
            return {"valid": False, "tier": "community", "reason": "unreadable_file", "source": str(lic_path)}

    return {"valid": False, "tier": "community", "reason": "community_default", "source": "default"}


def save_license(token: str, *, secret: str | None = None) -> dict[str, Any]:
    """校验并原子写入 ~/.reelcase/license.json（0600 权限）。"""
    info = verify_license(token, secret=secret)
    if not info.get("valid"):
        raise ValueError(f"授权码无效（{info.get('reason')}）")
    lic_path = license_file_path()
    lic_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        lic_path,
        json.dumps({"token": token.strip(), "holder": info["holder"], "tier": info["tier"]}, indent=2) + "\n",
    )
    try:
        os.chmod(lic_path, 0o600)
    except OSError:
        pass
    info["source"] = str(lic_path)
    return info


def clear_license() -> bool:
    lic_path = license_file_path()
    if lic_path.is_file():
        lic_path.unlink()
        return True
    return False


def check_entitlement(feature: str, *, enforce: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """v0.28.0 全开放：仅返回授权信息，不拦截任何功能。

    ``allowed`` 恒为 True；``entitled`` 仅表示当前令牌层级是否覆盖该特性，
    供 UI 展示徽章使用。``enforce`` / ``REELCASE_ENFORCE_LICENSE`` 参数保留
    仅为兼容调用方，不产生任何门禁效果。
    """
    required_tier = PRO_FEATURES.get(feature, "community")
    status = load_active_license()
    current_tier = status.get("tier", "community")
    entitled = TIER_ORDER.get(current_tier, 0) >= TIER_ORDER.get(required_tier, 0)
    return {
        "feature": feature,
        "required_tier": required_tier,
        "current_tier": current_tier,
        "allowed": True,
        "entitled": entitled,
        "strict": False,
        "status": status,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reelcase 离线授权码签发与校验工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_issue = sub.add_parser("issue", help="签发离线授权码")
    p_issue.add_argument("--holder", required=True)
    p_issue.add_argument("--tier", choices=("pro", "team"), default="pro")
    p_issue.add_argument("--seats", type=int, default=1)
    p_issue.add_argument("--days", type=int, default=365)
    p_issue.add_argument("--email", default="")
    p_issue.add_argument("--secret", default=None)

    p_verify = sub.add_parser("verify", help="校验授权码或当前本机授权状态")
    p_verify.add_argument("token", nargs="?", default=None)
    p_verify.add_argument("--secret", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "issue":
        print(issue_license(
            holder=args.holder,
            tier=args.tier,
            seats=args.seats,
            days=args.days,
            email=args.email,
            secret=args.secret,
        ))
        return 0
    if args.cmd == "verify":
        res = verify_license(args.token, secret=args.secret) if args.token else load_active_license(secret=args.secret)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("valid") else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
