from __future__ import annotations
import os
from app.main import app as fastapi_app
from fastapi.responses import JSONResponse

class VercelPathFixMiddleware:
    """
    Normalizes the ASGI scope path for Vercel Serverless Functions.
    When Vercel uses catch-all rewrites, it rewrites the internal request path
    to '/api/index.py' while placing the client's actual requested URL path
    in the 'x-matched-path' (or 'x-forwarded-uri' / 'x-vercel-matched-path') header.
    This middleware restores the original path so FastAPI matches routes correctly.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = dict(scope.get("headers", []))

            # Retrieve the original client-facing URL path from Vercel edge proxy headers
            matched = headers.get(b"x-matched-path", b"").decode("latin1")
            if not matched:
                matched = headers.get(b"x-vercel-matched-path", b"").decode("latin1")
            if not matched:
                matched = headers.get(b"x-forwarded-uri", b"").decode("latin1")

            path = scope.get("path", "")

            # Debug endpoint to verify Vercel environment and routing
            if path == "/__vercel_diag" or matched == "/__vercel_diag":
                diag = {
                    "status": "ok",
                    "scope_path": path,
                    "matched_path": matched,
                    "is_serverless": bool(os.environ.get("VERCEL")),
                    "has_database_url": bool(os.environ.get("DATABASE_URL")),
                    "headers": {k.decode("latin1", "ignore"): v.decode("latin1", "ignore") for k, v in headers.items()},
                }
                response = JSONResponse(diag)
                await response(scope, receive, send)
                return

            if matched:
                if "?" in matched:
                    url_path, query_str = matched.split("?", 1)
                    scope["path"] = url_path or "/"
                    if not scope.get("query_string"):
                        scope["query_string"] = query_str.encode("latin1")
                else:
                    scope["path"] = matched or "/"
                scope["raw_path"] = scope["path"].encode("latin1")
            else:
                # If no matched-path header, check if path begins with /api/index.py or /api/index
                if path in ("/api/index.py", "/api/index", "/api", "/api/"):
                    scope["path"] = "/"
                elif path.startswith("/api/index.py/"):
                    scope["path"] = path[len("/api/index.py"):]
                elif path.startswith("/api/index/"):
                    scope["path"] = path[len("/api/index"):]
                elif path.startswith("/api/") and not (
                    path.startswith("/api/spotlight")
                    or path.startswith("/api/dossier")
                    or path.startswith("/api/notifications")
                ):
                    scope["path"] = path[4:]  # strip leading /api
                scope["raw_path"] = scope["path"].encode("latin1")

        await self.app(scope, receive, send)

app = VercelPathFixMiddleware(fastapi_app)
