from sqlalchemy import text
from app.database import get_engine

order_id = "2e24304c-b43c-4337-a117-cb78e7583b3f"

query = text("""
SELECT
    o.status,
    o.payment_status,
    p.attempt_number,
    p.status AS attempt_status,
    p.failure_code
FROM orders AS o
LEFT JOIN payment_attempts AS p ON p.order_id = o.id
WHERE o.id = :order_id
ORDER BY p.attempt_number
""")

with get_engine().connect() as connection:
    for row in connection.execute(query, {"order_id": order_id}):
        print(dict(row._mapping))
