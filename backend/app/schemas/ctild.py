"""Schemas for Cross-Tenant Information Leakage Detection and Prevention (CTILD)."""

from __future__ import annotations

from typing import Any, Literal

from app.schemas.common import APIModel, UTCDateTime

IsolationScopeLiteral = Literal["tenant", "global"]
IsolationSeverityLiteral = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


class IsolationEventOut(APIModel):
    id: str
    tenant_id: str | None = None
    target_tenant_id: str | None = None
    user_id: str | None = None
    user_email: str | None = None
    event_type: str
    severity: IsolationSeverityLiteral
    resource_type: str | None = None
    resource_id: str | None = None
    endpoint: str | None = None
    ip_address: str | None = None
    blocked: bool = True
    alert_triggered: bool = False
    details: dict[str, Any] = {}
    created_at: UTCDateTime


class IsolationOverviewOut(APIModel):
    scope_applied: IsolationScopeLiteral = "tenant"
    is_platform_admin: bool = False
    total_events: int = 0
    blocked_count: int = 0
    alert_count: int = 0
    high_or_critical_count: int = 0
    events_last_24h: int = 0
    active_alerts: list[IsolationEventOut] = []
    events: list[IsolationEventOut] = []


class IsolationSelfCheckOut(APIModel):
    status: Literal["PASS", "FAIL"]
    checks_run: int
    checks_passed: int
    verified_boundaries: list[str] = []
    tested_at: UTCDateTime
    details: dict[str, Any] = {}
