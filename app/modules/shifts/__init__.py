from fastapi import FastAPI

from app.modules.shifts.router import router


def register_shifts(app: FastAPI):
    from app.modules.shifts.remittances import router as remittance_router

    app.include_router(router)
    app.include_router(remittance_router)
