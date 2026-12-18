"""Keep other websites away from the local web servers."""

from urllib.parse import urlsplit

from starlette.responses import JSONResponse

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class LocalOnlyMiddleware:
    """Stop other websites from driving JarvisMCP through the browser of the person using it.

    Any page can send requests to localhost. Without this, one could read files or send
    WhatsApp messages through the chat API. The Host check also stops DNS rebinding.
    """

    def __init__(self, app_):
        self.app = app_

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not self._allowed(scope):
            await JSONResponse({"error": "Only local pages can use this server."}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _allowed(scope) -> bool:
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope["headers"]}
        host = urlsplit(f"//{headers.get('host', 'localhost')}").hostname
        if host not in LOCAL_HOSTS:
            return False
        origin = headers.get("origin")
        if origin is None or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            return True
        return urlsplit(origin).hostname in LOCAL_HOSTS
