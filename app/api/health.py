"""Health & readiness endpoints for orchestration systems.

- GET /health/live  -> basic liveness
- GET /health/ready -> readiness, checks if critical resources initialized
"""
from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

router = APIRouter()

@router.get('/live')
async def live():
    return JSONResponse({'status': 'ok'})

@router.get('/ready')
async def ready(request: Request):
    app = request.app
    rag_ready = getattr(app.state, 'rag', None) is not None
    chat_ready = getattr(app.state, 'chat', None) is not None
    if rag_ready and chat_ready:
        return JSONResponse({'status': 'ready'})
    return JSONResponse({'status': 'initializing'}, status_code=503)
