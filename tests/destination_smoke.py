"""Local disposable UI database only. No Telegram calls."""

import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
from mobile_smoke import BASE, PASSWORD, no_overflow
from playwright.sync_api import expect, sync_playwright

url = os.environ["DATABASE_URL"]
assert urlsplit(url).hostname == "127.0.0.1" and url.endswith("_test")
title = "Visitas • " + "GrupoDeTeste" * 8
original = "Referência do formulário"
cid, bid, rid = uuid4(), uuid4(), uuid4()


async def seed(remove=False):
    c = await asyncpg.connect(url)
    try:
        async with c.transaction():
            if remove:
                await c.execute("DELETE FROM bookings WHERE id=$1", bid)
                await c.execute("DELETE FROM intake_requests WHERE id=$1", rid)
                await c.execute("DELETE FROM customers WHERE id=$1", cid)
                return
            await c.execute(
                "INSERT INTO customers(id,name,phone) VALUES ($1,'Teste Destino','11999991122')",
                cid,
            )
            await c.execute(
                """INSERT INTO intake_requests(id,name,telegram_phone,whatsapp,unit_name,
                group_name,mode,body,scheduled,prices,consent_at,client_hash,challenge_hash,status)
                VALUES ($1,'Teste','11999991122','11999991122','Unidade',$2,'closed','Texto',
                array[now()],array[6000],now(),'fake','fake','approved')""",
                rid,
                original,
            )
            await c.execute(
                """INSERT INTO bookings(id,customer,intake_id,scheduled,price,paid,state,
                consent,session_phone,session_enc,chat_id,group_name,body,mode)
                VALUES ($1,$2,$3,now()+interval '30 minutes',6000,now(),'linked',now(),
                '+5511999991122','fake',-1001234567890,'Texto antigo','Texto','closed')""",
                bid,
                cid,
                rid,
            )
            await c.execute(
                "INSERT INTO booking_destinations VALUES ($1,-1001234567890,$2)",
                bid,
                title,
            )
    finally:
        await c.close()


asyncio.run(seed())
try:
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.getenv("MOBILE_CHROMIUM") or None
        )
        page = browser.new_page(viewport={"width": 1440, "height": 940}, locale="pt-BR")
        page.set_default_timeout(6000)
        page.goto(BASE)
        page.locator('input[name="password"]').fill(PASSWORD)
        page.get_by_role("button", name="Entrar").click()
        expect(page.locator(".nextgroup")).to_have_text(title)
        page.locator("button.next").click()
        modal = page.locator("dialog")
        expect(modal.locator(".destination-detail strong")).to_have_text(title)
        expect(modal.locator(".destination-detail")).to_contain_text("-1001234567890")
        expect(modal.locator(".requested-detail b")).to_have_text(original)
        for width in (1440, 768, 390, 320):
            page.set_viewport_size({"width": width, "height": 800})
            modal.locator(".destination-detail").scroll_into_view_if_needed()
            no_overflow(page, str(width))
            assert modal.evaluate("d=> d.scrollWidth <= d.clientWidth + 1")
            assert modal.locator(".destination-detail").evaluate(
                "d=>d.scrollWidth<=d.clientWidth+1"
            )
            print("Destination", width, "OK", flush=True)
        browser.close()
finally:
    asyncio.run(seed(True))
