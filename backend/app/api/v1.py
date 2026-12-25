"""The v1 router. One place that names every feature module's surface.

Adding a module means adding one line here. No module imports another
module's router, so parallel work does not collide in this file beyond a
one-line addition.
"""

from fastapi import APIRouter, Depends

from app.modules.academic.router import router as academic_router
from app.modules.catalog.router import router as catalog_router
from app.modules.identity.router import me_router
from app.modules.identity.router import router as auth_router
from app.modules.library.router import router as library_router
from app.modules.ops.router import require_service_key
from app.modules.ops.router import router as ops_router
from app.modules.study.router import router as study_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(me_router)
api_router.include_router(academic_router)
api_router.include_router(catalog_router)
api_router.include_router(library_router)
api_router.include_router(study_router)
api_router.include_router(ops_router, dependencies=[Depends(require_service_key)])
