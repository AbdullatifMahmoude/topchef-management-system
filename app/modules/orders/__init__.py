from fastapi import FastAPI


def register_orders(app: FastAPI):
    from app.modules.orders.delivery import router as delivery_router
    from app.modules.orders.router import router
    app.include_router(router)
    app.include_router(delivery_router)
