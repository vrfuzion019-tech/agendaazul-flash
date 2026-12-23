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
title = "Visitas do grupo"
original = "Referência do formulário"
aid = uuid4()
cid, bid, rid = uuid4(), uuid4(), uuid4()


async def seed(remove=False):
    c = await asyncpg.connect(url)
    try:
        async with c.transaction():
            if remove:
                await c.execute(
                    "DELETE FROM personal_messages WHERE account_id=$1", aid
                )
                await c.execute("DELETE FROM telegram_accounts WHERE id=$1", aid)
                await c.execute(
                    "DELETE FROM customers WHERE phone='+5511999991234' AND name='Ana teste'"
                )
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
            await c.execute(
                "INSERT INTO telegram_accounts(id,telegram_id,phone,name,session_enc) VALUES($1,223344,'+5511999991234','Ana teste','fake')",
                aid,
            )
            await c.execute(
                """INSERT INTO personal_messages(account_id,scheduled,chat_id,group_name,body,mode)
                SELECT $1,scheduled,chat_id,$2,'Mensagem da Ana','closed' FROM bookings WHERE id=$3""",
                aid,
                title,
                bid,
            )
    finally:
        await c.close()


async def prep():
    import json
    from datetime import datetime, timezone
    c=await asyncpg.connect(url)
    wid=uuid4()
    mid=await c.fetchval("UPDATE personal_messages SET prepared_worker=$1,prepared_at=now() WHERE account_id=$2 RETURNING id",wid,aid)
    await c.execute("INSERT INTO booking_preparation(booking,prepared_worker,prepared_at) VALUES($1,$2,now())",bid,wid)
    data={str(i):dict(at=datetime.now(timezone.utc).isoformat(),closed=i==bid) for i in [mid,bid]}
    await c.execute("INSERT INTO delivery_worker_status(worker_id,build,status,drafts) VALUES($1,'magnata-4.7','online',$2)",wid,json.dumps(data))
    await c.close()

asyncio.run(seed())
asyncio.run(prep())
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
        modal = page.locator("dialog")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def navigate(label):
            if page.viewport_size["width"] <= 850:
                page.get_by_role("button", name="Menu", exact=True).click()
            page.locator(".dashboard-sidebar").get_by_role(
                "button", name=label, exact=True
            ).click()
            expect(page.locator("h1")).to_have_text(label)

        def check_details():
            expect(modal).to_contain_text("Mensagem da Ana")
            expect(modal).to_contain_text("Ana teste")
            expect(modal).to_contain_text("-1001234567890")
            expect(modal).to_contain_text("Fechado")
            expect(modal).not_to_contain_text("Teste Destino")
            assert modal.evaluate("d=> d.scrollWidth<=d.clientWidth+1")
            modal.locator(".modalhead button").click()

        for width in (1440, 390, 320):
            page.set_viewport_size({"width": width, "height": 830})
            navigate("Visão geral")
            expect(page.locator(".agenda .trow")).to_have_count(2)
            navigate("Agendamentos")
            expect(page.locator(".results .trow")).to_have_count(2)
            page.locator(".results .trow").filter(has_text="Ana teste").click()
            check_details()
            navigate("Clientes")
            expect(
                page.locator(".customers .trow").filter(has_text="Ana teste")
            ).to_have_count(1)
            navigate("Programadas")
            expect(
                page.get_by_role("button", name="Ver detalhes", exact=True)
            ).to_have_count(2)
            cards = page.locator(".personal-message")
            expect(cards.filter(has_text="Rascunho pronto")).to_have_count(2)
            expect(cards.filter(has_text="Aguardando o grupo fechar")).to_have_count(1)
            expect(cards.filter(has_text="Aguardando reabertura")).to_have_count(1)
            no_overflow(page, str(width))
            cards.filter(has_text="Ana teste").get_by_text("Ver detalhes").click()
            check_details()
            cards.filter(has_text="Teste Destino").get_by_text("Ver detalhes").click()
            expect(modal).to_contain_text(original)
            modal.locator(".modalhead button").click()
            print("Mixed schedule OK", width, flush=True)
        page.once("dialog", lambda dialog: dialog.accept())
        cards.filter(has_text="Ana teste").get_by_text("Cancelar envio").click()
        expect(cards).to_have_count(1)
        expect(cards.first).to_contain_text("Teste Destino")
        assert not errors, errors
        browser.close()
finally:
    asyncio.run(seed(True))
