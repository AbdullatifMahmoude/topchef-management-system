from fastapi import FastAPI


def register_user(app: FastAPI):
    from app.modules.users.delivery_registration import router as registration_router
    from app.modules.users.router import router
    app.include_router(router)
    app.include_router(registration_router)
