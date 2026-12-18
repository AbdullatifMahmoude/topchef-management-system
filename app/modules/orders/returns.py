from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.models import DeliveryReturn, Order


async def current_return(db: AsyncSession, order: Order) -> DeliveryReturn | None:
    return await db.scalar(select(DeliveryReturn).where(
        DeliveryReturn.order_id == order.id, DeliveryReturn.attempt == order.delivery_attempt,
    ))
