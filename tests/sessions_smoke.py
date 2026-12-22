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
title = "Visitas • Grupo de terça"
original = "Referência do formulário"
cid, bid, rid, aid = uuid4(), uuid4(), uuid4(), uuid4()


async def seed(remove=False):
    c = await asyncpg.connect(url)
    try:
        async with c.transaction():
            if remove:
                await c.execute("DELETE FROM events WHERE booking=$1", bid)
                await c.execute("DELETE FROM telegram_accounts WHERE id=$1", aid)
                await c.execute("DELETE FROM bookings WHERE id=$1", bid)
                await c.execute("DELETE FROM intake_requests WHERE id=$1", rid)
                await c.execute("DELETE FROM customers WHERE id=$1", cid)
                return
            await c.execute(
                """INSERT INTO telegram_accounts(id,telegram_id,phone,name,session_enc)
              VALUES($1,123456,'+5511999991122','Conta de teste','fake')""",
                aid,
            )
            await c.execute(
                "INSERT INTO telegram_groups VALUES ($1,-17,'Grupo privado',NULL)", aid
            )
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
        page.locator(".dashboard-sidebar").get_by_role("button", name="Sessões").click()
        panel = page.locator(".unified-sessions")
        cards = panel.locator(".personal-account")
        expect(cards).to_have_count(2)
        expect(page.locator("h1")).to_have_text("Sessões")
        expect(cards.last).to_contain_text(title)
        for label in ["Verificar sessão", "Remover", "Programar mensagem"]:
            expect(panel.get_by_role("button", name=label, exact=True)).to_have_count(2)
        for width in (1440, 1024, 768, 390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            no_overflow(page, str(width))
            assert cards.evaluate_all(
                "rows=>rows.every(r=>r.scrollWidth<=r.clientWidth+1)"
            )
            if os.environ.get("SESSION_PREVIEW"):
                page.locator(".content").screenshot(
                    path="/tmp/panel" + str(width) + ".png"
                )
            print("Unified sessions", width, "OK", flush=True)
        page.set_viewport_size({"width": 390, "height": 844})
        cards.last.get_by_text("Programar mensagem").click()
        expect(page.locator("dialog .booking-editor")).to_be_visible()
        page.locator("dialog .modalhead button").click()
        cards.first.get_by_text("Programar mensagem").click()
        expect(page.locator("dialog")).to_contain_text("Grupo privado")
        page.locator("dialog .modalhead button").click()
        panel.get_by_label("Pesquisar").fill("terça")
        expect(cards).to_have_count(1)
        panel.get_by_label("Pesquisar").fill("")
        expect(cards).to_have_count(2)
        page.route(
            "**/check-destination",
            lambda route: route.fulfill(json={"target_present": True}),
        )
        page.route(
            "**/groups/refresh", lambda route: route.fulfill(json={"groups": []})
        )
        cards.first.get_by_text("Verificar sessão").click()
        expect(
            page.get_by_text("Sessão verificada. Grupos disponíveis", exact=False)
        ).to_be_visible()
        cards.last.get_by_text("Verificar sessão").click()
        expect(
            page.get_by_text("Sessão verificada e destino confirmado.")
        ).to_be_visible()
        page.once("dialog", lambda d: d.accept())
        cards.last.get_by_text("Remover").click()
        expect(cards.last).to_contain_text("Concluir vínculo")
        expect(cards.first).to_contain_text("Sessão salva")
        page.once("dialog", lambda d: d.accept())
        cards.first.get_by_text("Remover").click()
        expect(cards).to_have_count(1)
        expect(cards.first).to_contain_text("Concluir vínculo")
        print("Session actions OK")
        browser.close()
finally:
    asyncio.run(seed(True))
