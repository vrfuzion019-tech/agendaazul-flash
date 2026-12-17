"""Browser regression checks against a disposable local server/database.

Run with Playwright installed, built frontend, and local test API running.
Never run this against production; it creates synthetic service requests.
"""
import os
import re
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, expect

BASE = os.getenv("MOBILE_TEST_URL", "http://127.0.0.1:8700")
assert urlparse(BASE).hostname in {"localhost", "127.0.0.1"}, "Local test server only."
PASSWORD = os.environ["MOBILE_TEST_PASSWORD"]


def no_overflow(page, context):
    dimensions = page.evaluate("""() => ({
        width: document.documentElement.clientWidth,
        scroll: document.documentElement.scrollWidth,
        offenders: [...document.querySelectorAll('body *')].filter(e => {
            const r=e.getBoundingClientRect(), s=getComputedStyle(e);
            return r.right>innerWidth+2 && s.visibility==='visible' && r.width>0;
        }).slice(0,12).map(e=>[e.tagName,e.className.baseVal||e.className])
    })""")
    assert dimensions["scroll"] <= dimensions["width"] + 1, (context, dimensions)


def visible_in_viewport(locator):
    locator.scroll_into_view_if_needed()
    expect(locator).to_be_visible()
    box = locator.bounding_box()
    viewport = locator.page.viewport_size
    assert box and box["x"] >= -1 and box["x"] + box["width"] <= viewport["width"] + 1, box


def run():
    with sync_playwright() as p:
        executable = os.getenv("MOBILE_CHROMIUM")
        browser = p.chromium.launch(
            executable_path=executable or None,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--no-zygote", "--single-process"] if executable else [],
        )
        context = browser.new_context(viewport={"width":390,"height":844}, is_mobile=True, has_touch=True)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        for width in (320, 390, 430, 768, 1280):
            page.set_viewport_size({"width":width,"height":844})
            page.goto(BASE+"/solicitar")
            expect(page.get_by_role("button", name="Enviar solicitação")).to_be_enabled()
            no_overflow(page, f"form {width}")
            visible_in_viewport(page.get_by_role("heading", name="Resumo"))
            visible_in_viewport(page.get_by_role("button", name="Enviar solicitação"))
            assert page.locator(".intake-sidebar").evaluate("(e)=>getComputedStyle(e).visibility") == "visible"
            if width == 390 and os.getenv("MOBILE_SNAPSHOT_DIR"):
                page.screenshot(path=os.path.join(os.environ["MOBILE_SNAPSHOT_DIR"],"form-review.png"))
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path=os.path.join(os.environ["MOBILE_SNAPSHOT_DIR"],"form-start.png"))
            print(f"FORM layout {width}px: OK", flush=True)
        # Real submission via browser on the smallest screen, with all three
        # modalities covered by the API tests and the conditional form exercised here.
        page.set_viewport_size({"width":320,"height":710})
        # Simulate a failed initial request: retry without refreshing the page.
        page.route("**/api/intake/challenge",lambda route:route.abort(),times=1)
        page.goto(BASE+"/solicitar")
        expect(page.get_by_text("Não foi possível carregar a verificação.",exact=False)).to_be_visible()
        page.get_by_role("button",name="Carregar verificação").click()
        expect(page.locator('[name="answer"]')).to_be_visible()
        # Native validation must not silently block a touch submission.
        page.get_by_role("button",name="Enviar solicitação").click()
        expect(page.get_by_role("alert")).to_have_text("Informe seu nome completo (de 2 a 100 caracteres).")
        page.get_by_role("button",name="Corrigir campo").click()
        expect(page.locator('[name="name"]')).to_be_focused()
        page.locator('[name="name"]').fill("Cliente Mobile Teste")
        page.locator('[name="telegram"]').fill("11987654321")
        page.locator('[name="whatsapp"]').fill("11987654321")
        page.locator('[name="group"]').fill("Grupo de teste responsivo")
        page.locator('[name="unit"]').fill("Unidade fictícia")
        page.locator('input[name="mode"][value="ok"]').check()
        page.locator('[name="guide_name"]').fill("Guia de teste")
        expect(page.locator('[name="trigger_text"]')).to_have_value("OK")
        page.locator('input[name="mode"][value="closed"]').check()
        expect(page.locator('[name="guide_name"]')).to_have_count(0)
        page.locator('input[name="mode"][value="clock"]').check()
        page.locator('[name="body"]').fill("Mensagem de teste local; não enviar ao Telegram.")
        page.locator('input[type="time"]').fill("20:00")
        page.get_by_role("button",name="Próximo mês").click()
        day = page.locator(".calendar-day:not(:disabled)").first
        expect(page.locator(".intake-review-link")).to_be_visible()
        page.get_by_role("button", name="Continuar para o resumo").click()
        expect(page.locator(".intake-verify label")).to_be_visible()
        question = page.locator(".intake-verify label").inner_text()
        nums = re.search(r"(\d+)\s*\+\s*(\d+)",question)
        assert nums, question
        answer = sum(int(n) for n in nums.groups())
        page.locator(".intake-verify input").fill(str(answer))
        page.locator('[name="consent"]').check()
        no_overflow(page, "completed 320px")
        page.get_by_role("button", name="Enviar solicitação").click()
        expect(page.get_by_role("alert")).to_have_text("Selecione pelo menos uma data no calendário.")
        page.get_by_role("button",name="Voltar ao calendário").click()
        day.click()
        page.get_by_role("button",name="Continuar para o resumo").click()
        expect(page.locator('[name="name"]')).to_have_value("Cliente Mobile Teste")
        page.locator('[name="consent"]').uncheck()
        page.get_by_role("button",name="Enviar solicitação").click()
        expect(page.get_by_role("alert")).to_have_text("Marque a autorização para enviar sua solicitação.")
        page.locator('[name="consent"]').check()
        page.locator('[name="answer"]').fill(str(answer+1))
        page.get_by_role("button",name="Enviar solicitação").click()
        expect(page.get_by_role("alert")).to_have_text("A soma está incorreta. Confira a resposta e tente novamente.")
        assert page.locator(".intake-verify label").inner_text()==question
        page.locator('[name="answer"]').fill(str(answer))
        # Expiry response: a new challenge appears, all other fields preserved.
        page.route("**/api/intake",lambda route:route.fulfill(status=422,json={"detail":"Verificação expirada. Gere uma nova pergunta."},headers={"X-Intake-Error":"challenge_expired"}),times=1)
        page.get_by_role("button",name="Enviar solicitação").click()
        expect(page.get_by_role("alert")).to_contain_text("A verificação expirou.")
        expect(page.locator('[name="answer"]')).to_be_enabled()
        expect(page.locator('[name="answer"]')).to_have_value("")
        expect(page.locator('[name="name"]')).to_have_value("Cliente Mobile Teste")
        expect(page.locator('[name="consent"]')).to_be_checked()
        nums=re.search(r"(\d+)\s*\+\s*(\d+)",page.locator(".intake-verify label").inner_text())
        page.locator('[name="answer"]').fill(str(sum(map(int,nums.groups()))))

        # Server commits the request but the mobile connection loses the result.
        # The retry must retrieve the protocol, not duplicate the submission.
        committed=[]
        def lose_response(route):
            response=route.fetch()
            assert response.ok,response.text()
            committed.append(response.json()["receipt"])
            route.abort()
        page.route("**/api/intake",lose_response,times=1)
        page.get_by_role("button",name="Enviar solicitação").click()
        expect(page.get_by_role("button",name="Confirmar envio novamente")).to_be_visible()
        expect(page.get_by_role("alert")).to_contain_text("Ainda não conseguimos confirmar")
        page.get_by_role("button",name="Confirmar envio novamente").click()
        expect(page.get_by_role("heading", name="Solicitação recebida!")).to_be_visible(timeout=10000)
        assert page.locator(".intake-receipt > strong").inner_text()==committed[0]
        print("FORM failure recovery: initial load, missing fields, consent, wrong sum, expiry, lost response: OK",flush=True)
        receipt = page.locator(".intake-receipt > strong").inner_text()
        no_overflow(page,"receipt 320px")
        print(f"FORM submitted, receipt {receipt}: OK", flush=True)
        page.goto(BASE)
        page.locator('input[name="password"]').fill(PASSWORD)
        page.get_by_role("button",name="Entrar").click()
        expect(page.get_by_role("heading",name="Visão geral")).to_be_visible(timeout=10000)
        tabs = ["Visão geral","Agendamentos","Programadas","Clientes","Sessões","Financeiro","Regras do serviço","Solicitações"]
        for width in (320,390,430,768,1280):
            page.set_viewport_size({"width":width,"height":800})
            for tab in tabs:
                if width <= 850:
                    page.get_by_role("button",name="Menu",exact=True).click()
                page.locator(".dashboard-sidebar").get_by_role("button",name=tab,exact=True).click()
                expect(page.get_by_role("heading",name=tab,exact=True)).to_be_visible()
                if width <= 850:
                    expect(page.locator(".dashboard-sidebar")).to_be_hidden()
                if tab=="Solicitações":
                    expect(page.get_by_text("Cliente Mobile Teste")).to_be_visible()
                no_overflow(page, f"admin {width} {tab}")
                if width in (390,1280) and tab in {"Visão geral","Solicitações"} and os.getenv("MOBILE_SNAPSHOT_DIR"):
                    page.screenshot(path=os.path.join(os.environ["MOBILE_SNAPSHOT_DIR"],f"admin-{width}-{tabs.index(tab)}.png"))
            print(f"ADMIN 8 tabs {width}px: OK", flush=True)
        page.set_viewport_size({"width":320,"height":710})
        page.locator(".mobiletabs").get_by_role("button",name="Solicitações").click()
        page.get_by_role("button",name="Ver detalhes").first.click()
        visible_in_viewport(page.get_by_role("button",name="Aprovar e criar agendamentos").first)
        no_overflow(page,"request details")
        # No real Telegram sessions are created. Approval only creates a
        # pending-payment booking in the test database.
        page.once("dialog", lambda d:d.accept())
        page.get_by_role("button",name="Aprovar e criar agendamentos").first.click()
        expect(page.get_by_text("Agendamentos criados. Confirme o Pix quando recebido.")).to_be_visible()
        page.locator(".mobiletabs").get_by_role("button",name="Sessões").click()
        page.get_by_role("button",name="Adicionar sessão").first.click()
        expect(page.get_by_role("dialog")).to_be_visible()
        visible_in_viewport(page.get_by_role("button",name="Enviar código"))
        no_overflow(page,"session dialog")
        page.get_by_role("button",name="Fechar",exact=True).click()
        page.locator(".mobiletabs").get_by_role("button",name="Agenda").click()
        page.get_by_role("button",name="Novo agendamento").click()
        expect(page.get_by_role("dialog")).to_be_visible()
        no_overflow(page,"booking dialog")
        page.get_by_role("button",name="Fechar",exact=True).click()
        print("ADMIN request approved, session and scheduling dialogs: OK", flush=True)
        assert not errors, errors
        context.close()
        browser.close()

if __name__ == "__main__":
    run()
