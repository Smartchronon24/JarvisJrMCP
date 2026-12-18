"""Bookkeeping REST API, used by the Jarvis app and the JarvisMCP dashboard."""

from starlette.responses import JSONResponse
from starlette.routing import Route


async def get_usage_providers(request):
    """
    GET /api/usage/providers
    Returns quota status for all known providers in one call.
    """
    from app.bookkeeping.service import bookkeeping_service
    return JSONResponse(bookkeeping_service.get_all_providers_quota_status())


async def get_usage_provider(request):
    """
    GET /api/usage/providers/{provider}
    Returns quota status for a single provider with auto-period-advancement.
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params["provider"]
    return JSONResponse(bookkeeping_service.get_provider_usage(provider))


async def patch_usage_provider(request):
    """
    PATCH /api/usage/providers/{provider}
    Update quota_limit and/or period_start at runtime — no code change required.
    Body: { "quota_limit": 1000, "period_start": "2026-09-10", "baseline_used": 16 }
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params["provider"]
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    quota_limit = data.get("quota_limit")
    period_start = data.get("period_start")
    baseline_used = data.get("baseline_used")

    if quota_limit is not None and not isinstance(quota_limit, int):
        return JSONResponse({"error": "quota_limit must be an integer"}, status_code=400)
    if baseline_used is not None and (not isinstance(baseline_used, int) or baseline_used < 0):
        return JSONResponse({"error": "baseline_used must be a non-negative integer"}, status_code=400)

    result = bookkeeping_service.update_provider_quota(
        provider=provider,
        quota_limit=quota_limit,
        period_start=period_start,
        baseline_used=baseline_used,
    )
    if "error" in result:
        return JSONResponse(result, status_code=500)
    return JSONResponse(result)


async def get_usage_providers_recent(request):
    """
    GET /api/usage/providers/{provider}/recent?limit=50
    Recent individual operations for a provider (timeline view).
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params.get("provider")
    try:
        limit = int(request.query_params.get("limit", 50))
    except ValueError:
        limit = 50
    return JSONResponse(bookkeeping_service.get_recent_provider_usage(provider=provider, limit=limit))


async def get_usage_providers_period(request):
    """
    GET /api/usage/providers/{provider}/period?from=YYYY-MM-DD&to=YYYY-MM-DD
    Arbitrary date-range usage query for a provider.
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params["provider"]
    from_date = request.query_params.get("from")
    to_date = request.query_params.get("to")

    if not from_date:
        return JSONResponse({"error": "Missing 'from' query parameter"}, status_code=400)

    return JSONResponse(bookkeeping_service.get_usage_for_period(provider, from_date, to_date))


async def get_usage_llm(request):
    """
    GET /api/usage/llm
    Aggregate summary of LLM usage by role (router/worker/fallback) and model.
    """
    from app.bookkeeping.service import bookkeeping_service
    return JSONResponse(bookkeeping_service.get_llm_usage_summary())


async def get_usage_llm_recent(request):
    """
    GET /api/usage/llm/recent?role=router&limit=50
    Recent individual LLM invocations, optionally filtered by role.
    """
    from app.bookkeeping.service import bookkeeping_service
    role = request.query_params.get("role")
    try:
        limit = int(request.query_params.get("limit", 50))
    except ValueError:
        limit = 50
    return JSONResponse(bookkeeping_service.get_recent_llm_usage(role=role, limit=limit))


async def get_usage_tool_calls(request):
    """
    GET /api/usage/tools?outcome=rejected&limit=100
    Tool calls the model asked for, newest first: succeeded, rejected, failed or blocked.
    """
    from app.bookkeeping.service import TOOL_CALL_OUTCOMES, bookkeeping_service
    outcome = request.query_params.get("outcome") or None
    if outcome is not None and outcome not in TOOL_CALL_OUTCOMES:
        return JSONResponse(
            {"error": f"outcome must be one of: {', '.join(TOOL_CALL_OUTCOMES)}"}, status_code=400
        )
    try:
        limit = int(request.query_params.get("limit", 100))
    except ValueError:
        limit = 100
    return JSONResponse(bookkeeping_service.get_tool_calls(outcome=outcome, limit=limit))


async def get_usage_tool_summary(request):
    """GET /api/usage/tools/summary — totals by outcome and per tool."""
    from app.bookkeeping.service import bookkeeping_service
    return JSONResponse(bookkeeping_service.get_tool_call_summary())


def routes() -> list[Route]:
    return [
        Route("/api/usage/providers", endpoint=get_usage_providers, methods=["GET"]),
        Route("/api/usage/providers/{provider}", endpoint=get_usage_provider, methods=["GET"]),
        Route("/api/usage/providers/{provider}", endpoint=patch_usage_provider, methods=["PATCH"]),
        Route("/api/usage/providers/{provider}/recent", endpoint=get_usage_providers_recent, methods=["GET"]),
        Route("/api/usage/providers/{provider}/period", endpoint=get_usage_providers_period, methods=["GET"]),
        Route("/api/usage/llm", endpoint=get_usage_llm, methods=["GET"]),
        Route("/api/usage/llm/recent", endpoint=get_usage_llm_recent, methods=["GET"]),
        Route("/api/usage/tools", endpoint=get_usage_tool_calls, methods=["GET"]),
        Route("/api/usage/tools/summary", endpoint=get_usage_tool_summary, methods=["GET"]),
    ]
