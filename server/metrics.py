"""Medições sem telefone, mensagem, código ou chave de sessão."""
import json
import os


def region():
    return os.getenv("FLASH_REGION") or os.getenv("RENDER_REGION") or (
        "oregon" if os.getenv("RENDER_SERVICE_ID") in
        {"srv-dchk1j1ksfps739edf40", "srv-dchk1j1ksfps739edf2g"} else None
    )


async def store(pool, rule, data):
    saved = rule.get("account_id") is not None
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO performance_events(origin,job,owner_id,metrics)
            VALUES($1,$2,$3,$4::jsonb) ON CONFLICT(origin, job) DO NOTHING""",
            "saved" if saved else "managed", rule["id"],
            rule["account_id"] if saved else rule["id"], json.dumps(data)
        )
