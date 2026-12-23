# Changelog — V1 Stabilization

## Unreleased (Local Working Tree — Not Committed)

### Security
- Removed frontend authentication bypass in `frontend/lib/auth/auth-context.tsx` (failed login / `/auth/me` no longer grants `SUPER_ADMIN`).
- Removed `"*"` wildcard from `cors_origins` in `backend/app/core/config.py`.
- Restored `PBKDF2_ITERATIONS = 600_000` in `backend/app/core/security.py`.
- Hardened `integrations/web/security.py` to block private, loopback, link-local, multicast, reserved, unspecified, and IPv4-mapped IPv6 SSRF targets.
- Fixed `integrations/web/fetcher.py` to resolve all redirect targets with `urljoin` before SSRF validation.

### Fixed
- Added missing runtime dependencies (`sqlalchemy[asyncio]`, `greenlet`, `python-multipart`) to `backend/requirements.txt` and `requirements.txt`.
- Guarded unguarded `backend.app.api.v1.autonomous_data_knowledge_os` import in `backend/app/api/v1/router.py`.
- Configured `backend/app/core/database.py` to fail loudly in `production` when the primary database is unreachable.
- Removed production `localhost` fallback URLs from `frontend/lib/api/client.ts`.
- Removed silent mock data fallbacks from `frontend/lib/api/dashboard.ts` and `frontend/lib/api/leads.ts`.
- Prevented `QualificationAgent` from overwriting deterministic explanations with mock/fallback AI responses.
- Updated `AuditAgent` to honor `audit_mode` instead of hardcoding `"MOCK"`.

### Added
- `integrations/ai/providers/gemini.py`: Real Google Gemini REST adapter via `httpx`.
- Updated `integrations/ai/router.py` with env-based provider routing and explicit `mock_fallback` labeling.
- `agents/recommendation/__init__.py` and `agents/recommendation/agent.py`: Dedicated V1 `RecommendationAgent`.
- `docs/v1/*`: Baseline audit, implementation plan, progress tracker, architecture, test report, release checklist, and changelog.
