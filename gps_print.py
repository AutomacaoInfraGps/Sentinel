def gerar_print_rede_universo(timeout: int = 30) -> None:
    # Gera um "print" do portal Rede Universo na base publica configurada.
    #
    # Sem Selenium: usa Edge/Chrome headless por CLI (subprocess). Com Selenium instalado, usa Selenium.
    # Logs do navegador são silenciados.
    # Se não gerar imagem, cria placeholder HTML igual GPS
    def criar_placeholder():
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        UNIVERSO_HTML.write_text(
            f"""<!doctype html>\n<html lang='pt-br'>\n<head>\n  <meta charset='utf-8'>\n  <title>Rede Universo</title>\n  <style>body{{font-family:Segoe UI,Arial;margin:16px}}.note{{color:#666}}</style>\n</head>\n<body>\n  <div class='note'>Prévia indisponível no momento. ({ts})</div>\n  <p><a href='{url}' target='_blank'>Abrir Rede Universo</a></p>\n</body>\n</html>""",
            encoding="utf-8",
        )
    """Gera o print do portal Rede Universo."""
    from pathlib import Path
    import time
    import os
    ensure_directories()
    OUTPUT_DIR_PUBLIC.mkdir(parents=True, exist_ok=True)
    # Garante criação do diretório output/public
    from datetime import datetime
    now = datetime.now()
    ano = str(now.year)
    mes = f"{now.month:02d}"
    dia = f"{now.day:02d}"
    public_base = OUTPUT_DIR_PUBLIC / "public"
    public_dir = public_base / ano / mes / dia
    public_dir.mkdir(parents=True, exist_ok=True)
    print(f"[DEBUG] public_dir: {public_dir}")
    # Atualiza caminhos dos prints
    UNIVERSO_IMG = public_dir / "rede_universo.png"
    UNIVERSO_HTML = public_dir / "rede_universo.html"
    # Caminho absoluto para debug
    UNIVERSO_IMG = public_base / "rede_universo.png"
    UNIVERSO_HTML = public_base / "rede_universo.html"
    print(f"[DEBUG] UNIVERSO_IMG: {UNIVERSO_IMG}")
    print(f"[DEBUG] UNIVERSO_HTML: {UNIVERSO_HTML}")
    print(f"[DEBUG] OUTPUT_DIR_PUBLIC exists: {OUTPUT_DIR_PUBLIC.exists()}")
    print(f"[DEBUG] Current working dir: {os.getcwd()}")
    url = SATURNO_PORTAL.get("url", "https://portal.exemplo.local/guest")
    try:
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        opts = webdriver.EdgeOptions()
        opts.add_argument("--headless=new")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        opts.add_argument("--window-size=1366,768")
        opts.add_argument(f"--user-data-dir={PUBLIC_BASE / 'browser_profile'}")
        drv = webdriver.Edge(options=opts)
        try:
            drv.get(url)
            WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(2)
            # Captura WI-FI
            try:
                wifi_clicked = False
                for xpath in [
                    "//button[contains(.,'WI-FI')]",
                    "//a[contains(.,'WI-FI')]",
                    "//div[contains(.,'WI-FI')]",
                    "//span[contains(.,'WI-FI')]",
                    "//*[contains(text(),'WI-FI')]"
                ]:
                    btns = drv.find_elements(By.XPATH, xpath)
                    for btn in btns:
                        if btn.is_displayed():
                            btn.click()
                            print(f"[DEBUG] Clique WI-FI realizado via {xpath}")
                            wifi_clicked = True
                            time.sleep(1)
                            break
                    if wifi_clicked:
                        break
            except Exception as e:
                print(f"[DEBUG] Falha ao clicar WI-FI: {e}")
            wifi_img = public_dir / "rede_universo_wifi.png"
            drv.save_screenshot(str(wifi_img))
            wifi_html = public_dir / "rede_universo_wifi.html"
            wifi_html.write_text(_html_from_image_base64(wifi_img), encoding="utf-8")
            print(f"[DEBUG] Screenshot WI-FI salvo: {wifi_img.exists()} tamanho: {wifi_img.stat().st_size if wifi_img.exists() else 0}")
            print(f"[DEBUG] HTML WI-FI gerado: {wifi_html.exists()} tamanho: {wifi_html.stat().st_size if wifi_html.exists() else 0}")

            # Captura DIRETORIA
            try:
                # Clica diretamente no botão da aba DIRETORIA
                btn = drv.find_element(By.CSS_SELECTOR, '.switcher-signup')
                drv.execute_script('arguments[0].click();', btn)
                # Força visualmente a ativação da aba DIRETORIA
                js_force_active = '''
                    var wrappers = document.querySelectorAll('.form-wrapper');
                    wrappers.forEach(function(w, i) {
                        w.classList.remove('is-active');
                    });
                    var btns = document.querySelectorAll('.switcher');
                    btns.forEach(function(b, i) {
                        b.classList.remove('active');
                    });
                    // Ativa a segunda aba (DIRETORIA)
                    if (wrappers.length > 1) {
                        wrappers[1].classList.add('is-active');
                        btns[1].classList.add('active');
                    }
                '''
                drv.execute_script(js_force_active)
                print("[DEBUG] Forçou ativação visual da aba DIRETORIA")
                time.sleep(2)
            except Exception as e:
                print(f"[DEBUG] Falha ao ativar DIRETORIA: {e}")
            # Loga HTML da página para depuração
            page_html = drv.page_source
            with open(str(public_dir / "debug_diretoria.html"), "w", encoding="utf-8") as f:
                f.write(page_html)
            print(f"[DEBUG] HTML da aba DIRETORIA salvo em debug_diretoria.html (tamanho: {len(page_html)})")
            diretoria_img = public_dir / "rede_universo_diretoria.png"
            drv.save_screenshot(str(diretoria_img))
            diretoria_html = public_dir / "rede_universo_diretoria.html"
            diretoria_html.write_text(_html_from_image_base64(diretoria_img), encoding="utf-8")
            print(f"[DEBUG] Screenshot DIRETORIA salvo: {diretoria_img.exists()} tamanho: {diretoria_img.stat().st_size if diretoria_img.exists() else 0}")
            print(f"[DEBUG] HTML DIRETORIA gerado: {diretoria_html.exists()} tamanho: {diretoria_html.stat().st_size if diretoria_html.exists() else 0}")

            # Captura geral (default)
            drv.save_screenshot(str(UNIVERSO_IMG))
            UNIVERSO_HTML.write_text(_html_from_image_base64(UNIVERSO_IMG), encoding="utf-8")
            print(f"[DEBUG] Screenshot geral salvo: {UNIVERSO_IMG.exists()} tamanho: {UNIVERSO_IMG.stat().st_size if UNIVERSO_IMG.exists() else 0}")
            print(f"[DEBUG] HTML geral gerado: {UNIVERSO_HTML.exists()} tamanho: {UNIVERSO_HTML.stat().st_size if UNIVERSO_HTML.exists() else 0}")
            return
        finally:
            drv.quit()
    except Exception as e:
        print(f"[DEBUG] Selenium falhou: {e}")
        browser = _find_browser_exe()
        if not browser:
            raise RuntimeError("Não encontrei msedge.exe nem chrome.exe. Instale Edge ou Chrome no servidor.")
        screenshot_name = "screenshot_universo.png"
        screenshot_path = public_base / "screenshot_universo.png"
        try:
            if screenshot_path.exists():
                screenshot_path.unlink()
        except Exception:
            pass
        args_base = [
            browser,
            "--disable-gpu",
            "--disable-software-rasterizer",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-service-autorun",
            "--disable-logging",
            "--log-level=3",
            "--window-size=1366,768",
            f"--user-data-dir={PUBLIC_BASE / 'browser_profile'}",
            "--screenshot",
            url,
        ]
        try:
            _silent_run(args_base + ["--headless=new"], cwd=OUTPUT_DIR_PUBLIC, timeout=90)
        except Exception as e:
            print(f"[DEBUG] Headless CLI falhou: {e}")
            _silent_run(args_base + ["--headless"], cwd=OUTPUT_DIR_PUBLIC, timeout=90)
        print(f"[DEBUG] Screenshot CLI salvo: {screenshot_path.exists()} tamanho: {screenshot_path.stat().st_size if screenshot_path.exists() else 0}")
        try:
            if UNIVERSO_IMG.exists():
                UNIVERSO_IMG.unlink()
        except Exception:
            pass
        screenshot_path.rename(UNIVERSO_IMG)
        UNIVERSO_HTML.write_text(_html_from_image_base64(UNIVERSO_IMG), encoding="utf-8")
        print(f"[DEBUG] HTML gerado: {UNIVERSO_HTML.exists()} tamanho: {UNIVERSO_HTML.stat().st_size if UNIVERSO_HTML.exists() else 0}")
# gps_print.py
# Gera um "print" do GPS Amigo no Public:
#   - C:\Users\Public\Automacao\output\gps_amigo.png
#   - C:\Users\Public\Automacao\output\print_temp.html (HTML com a imagem em base64)
#
# Sem Selenium: usa Edge/Chrome headless por CLI (subprocess). Com Selenium instalado, usa Selenium.
# Logs do navegador são silenciados.

from pathlib import Path
import base64
import os
import subprocess
import time
from datetime import datetime


from config import (
    OUTPUT_DIR_PUBLIC,
    GPS_HTML,
    APPGATE_HTML,
    APPGATE_IMG,
    UNIFI_CLIENTS_HTML,
    UNIFI_CLIENTS_IMG,
    GPS_CONFIG,
    APPGATE_CONFIG,
    UNIFI_CONFIG,
    UNIFI_CLIENTS_DASHBOARD,
    SATURNO_PORTAL,
    SATURNO_OUTPUT_BASE,
    ensure_directories,
    PUBLIC_BASE,
)

# GPS_IMG pode não existir no config; definimos padrão aqui.
try:
    from config import GPS_IMG  # opcional no seu config.py
except Exception:
    GPS_IMG = OUTPUT_DIR_PUBLIC / "gps_amigo.png"


def ensure_gps_placeholder() -> None:
    """Cria um placeholder se o print não existir, sem H2 interno para evitar barra duplicada."""
    ensure_directories()
    OUTPUT_DIR_PUBLIC.mkdir(parents=True, exist_ok=True)
    GPS_HTML.parent.mkdir(parents=True, exist_ok=True)

    if not GPS_HTML.exists():
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        GPS_HTML.write_text(
            f"""<!doctype html>
<html lang="pt-br">
<head>
  <meta charset="utf-8">
  <title>GPS Amigo</title>
  <style>
    body{{font-family:Segoe UI,Arial;margin:16px}}
    .note{{color:#666}}
  </style>
</head>
<body>
  <div class="note">Prévia indisponível no momento. ({ts})</div>
  <p><a href="{GPS_CONFIG.get('url','https://gpsamigo.com.br/login.php')}" target="_blank">Abrir GPS Amigo</a></p>
</body>
</html>""",
            encoding="utf-8",
        )



def _html_from_image_base64(png_path: Path) -> str:
    b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
    return f"""<!doctype html>
<html lang="pt-br"><head><meta charset="utf-8"><title>GPS Amigo</title>
<style>body{{font-family:Segoe UI,Arial;margin:16px}}</style></head>
<body>
  <img alt="GPS Amigo" style="max-width:100%; height:auto;" src="data:image/png;base64,{b64}">
</body></html>"""


def _html_from_named_image_base64(png_path: Path, title: str) -> str:
        b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
        return f"""<!doctype html>
<html lang="pt-br"><head><meta charset="utf-8"><title>{title}</title>
<style>body{{font-family:Segoe UI,Arial;margin:16px}}</style></head>
<body>
    <img alt="{title}" style="max-width:100%; height:auto;" src="data:image/png;base64,{b64}">
</body></html>"""


def _find_browser_exe() -> str | None:
    """Procura Edge (preferência) ou Chrome instalados."""
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / r"Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def _wait_for_any_xpath(drv, xpaths: list[str], timeout: int):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    def _predicate(_):
        for xpath in xpaths:
            try:
                elements = drv.find_elements(By.XPATH, xpath)
            except Exception:
                continue
            visible = [element for element in elements if element.is_displayed()]
            if visible:
                return visible[0]
        return False

    return WebDriverWait(drv, timeout).until(_predicate)


def _find_clickable_by_text(drv, texts: list[str]):
    from selenium.webdriver.common.by import By

    lowered = [text.strip().lower() for text in texts if text]
    if not lowered:
        return None

    elements = drv.find_elements(By.XPATH, "//button|//a|//span|//div|//label")
    for element in elements:
        try:
            text = (element.text or "").strip().lower()
        except Exception:
            continue
        if text in lowered and element.is_displayed():
            return element
    return None


def _click_element(drv, element) -> None:
    drv.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    try:
        element.click()
    except Exception:
        drv.execute_script("arguments[0].click();", element)


def _find_visible_element_by_text(drv, texts: list[str]):
    from selenium.webdriver.common.by import By

    lowered = [text.strip().lower() for text in texts if text]
    if not lowered:
        return None

    elements = drv.find_elements(By.XPATH, "//*[self::button or self::a or self::div or self::span or self::li]")
    for element in elements:
        try:
            text = (element.text or "").strip().lower()
        except Exception:
            continue
        if text in lowered and element.is_displayed():
            return element
    return None


def _aplicar_filtro_unifi_por_coluna_wifi(drv, wifi_filter: str) -> bool:
    script = r'''
    const target = (arguments[0] || '').trim().toLowerCase();
    if (!target) return false;

    const tables = Array.from(document.querySelectorAll('table'));
    for (const table of tables) {
        const headers = Array.from(table.querySelectorAll('thead th, tr th'));
        let wifiIndex = -1;
        headers.forEach((header, index) => {
            const text = (header.innerText || header.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
            if (text === 'wifi') wifiIndex = index;
        });
        if (wifiIndex < 0) continue;

        let visibleRows = 0;
        const rows = Array.from(table.querySelectorAll('tbody tr'));
        rows.forEach((row) => {
            const cells = Array.from(row.querySelectorAll('td'));
            if (!cells.length || cells.length <= wifiIndex) return;
            const wifiText = (cells[wifiIndex].innerText || cells[wifiIndex].textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
            if (wifiText === target) {
                row.style.display = '';
                visibleRows += 1;
            } else {
                row.style.display = 'none';
            }
        });

        const dropdowns = Array.from(document.querySelectorAll('[role="listbox"], [role="menu"], .dropdown-menu, .popover, .tooltip'));
        dropdowns.forEach((el) => { el.style.display = 'none'; });

        return visibleRows > 0;
    }
    return false;
    '''
    return bool(drv.execute_script(script, wifi_filter))


def _wait_for_unifi_login(drv, timeout: int):
    return _wait_for_any_xpath(drv, [
        "//input[@type='password']",
        "//input[contains(translate(@name,'PASSWORD','password'),'password')]",
        "//input[contains(translate(@placeholder,'SENHAPASSWORD','senhapassword'),'password') or contains(translate(@placeholder,'SENHAPASSWORD','senhapassword'),'senha')]",
    ], timeout)


def _wait_for_unifi_clients_page(drv, timeout: int):
    return _wait_for_any_xpath(drv, [
        "//input[@type='search']",
        "//input[contains(translate(@placeholder,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'search') or contains(translate(@placeholder,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'pesquisar') or contains(translate(@placeholder,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'procurar')]",
        "//*[contains(translate(normalize-space(.),'CLIENT DEVICES','client devices'),'client devices')]",
        "//*[contains(translate(normalize-space(.),'802.1X IDENTITY','802.1x identity'),'802.1x identity')]",
    ], timeout)


def gerar_print_unifi_clientes_marte(timeout: int = 60) -> Path:
    """Gera um print autenticado da controladora UniFi filtrada pela Rede MARTE."""
    ensure_directories()
    OUTPUT_DIR_PUBLIC.mkdir(parents=True, exist_ok=True)
    UNIFI_CLIENTS_HTML.parent.mkdir(parents=True, exist_ok=True)

    host = (UNIFI_CONFIG.get("host") or "").strip()
    port = int(UNIFI_CONFIG.get("port") or 8443)
    username = (UNIFI_CLIENTS_DASHBOARD.get("username") or UNIFI_CONFIG.get("username") or "").strip()
    password = UNIFI_CLIENTS_DASHBOARD.get("password") or UNIFI_CONFIG.get("password") or ""
    site = (UNIFI_CLIENTS_DASHBOARD.get("site") or "brihqlgm").strip()
    clients_path = (UNIFI_CLIENTS_DASHBOARD.get("clients_path") or f"/manage/{site}/clients/online").strip()
    wifi_filter = (UNIFI_CLIENTS_DASHBOARD.get("wifi_filter") or "MARTE").strip()
    title = (UNIFI_CLIENTS_DASHBOARD.get("title") or "Rede MARTE").strip()

    if not host:
        raise RuntimeError("unifi_controller.host nao configurado no environment.json")
    if not username or not password:
        raise RuntimeError("Credenciais da controladora UniFi nao configuradas no environment.json")

    base_url = f"https://{host}:{port}"
    target_url = f"{base_url}{clients_path if clients_path.startswith('/') else '/' + clients_path}"

    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    opts = webdriver.EdgeOptions()
    opts.add_argument("--headless=new")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-extensions")
    opts.add_argument("--disable-background-networking")
    opts.add_argument("--remote-debugging-port=0")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    opts.add_argument("--ignore-certificate-errors")
    opts.add_argument("--allow-insecure-localhost")
    opts.add_argument("--window-size=1920,1400")
    opts.add_argument(f"--user-data-dir={PUBLIC_BASE / 'browser_profile_unifi_clients'}")
    opts.set_capability("acceptInsecureCerts", True)

    drv = webdriver.Edge(options=opts)
    try:
        drv.get(target_url)
        WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        time.sleep(3)

        login_required = False
        try:
            _wait_for_unifi_login(drv, 10)
            login_required = True
        except Exception:
            login_required = False

        if login_required:
            username_input = _find_input(drv, [
                "//input[@type='email' or @type='text'][1]",
                "//input[contains(translate(@name,'USERNAMEEMAILLOGIN','usernameemaillogin'),'user') or contains(translate(@name,'USERNAMEEMAILLOGIN','usernameemaillogin'),'email') or contains(translate(@name,'USERNAMEEMAILLOGIN','usernameemaillogin'),'login')]",
                "//input[contains(translate(@placeholder,'USERNAMEEMAILLOGINUSUARIO','usernameemailloginusuario'),'user') or contains(translate(@placeholder,'USERNAMEEMAILLOGINUSUARIO','usernameemailloginusuario'),'email') or contains(translate(@placeholder,'USERNAMEEMAILLOGINUSUARIO','usernameemailloginusuario'),'usuario')]",
            ])
            password_input = _find_input(drv, [
                "//input[@type='password']",
                "//input[contains(translate(@name,'PASSWORD','password'),'password')]",
            ])

            if username_input:
                username_input.clear()
                username_input.send_keys(username)
            if not password_input:
                raise RuntimeError("Campo de senha da controladora UniFi nao encontrado")
            password_input.clear()
            password_input.send_keys(password)

            submit = _find_clickable_by_text(drv, ["sign in", "login", "entrar", "acessar"])
            if submit:
                _click_element(drv, submit)
            else:
                password_input.send_keys(Keys.ENTER)

            WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(5)
            drv.get(target_url)
            WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(4)

        _wait_for_unifi_clients_page(drv, timeout)

        wifi_button = _find_clickable_by_text(drv, ["wifi", "wi-fi"])
        if wifi_button:
            _click_element(drv, wifi_button)
            time.sleep(2)

        search_input = _find_input(drv, [
            "//input[@type='search']",
            "//input[contains(translate(@placeholder,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'search') or contains(translate(@placeholder,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'pesquisar') or contains(translate(@placeholder,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'procurar')]",
            "//input[contains(translate(@aria-label,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'search') or contains(translate(@aria-label,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'pesquisar') or contains(translate(@aria-label,'SEARCHPESQUISARPROCURAR','searchpesquisarprocurar'),'procurar')]",
        ])
        if not search_input:
            raise RuntimeError("Campo de busca da pagina de clientes UniFi nao encontrado")

        search_input.click()
        drv.execute_script(
            "arguments[0].value = arguments[1];"
            "arguments[0].dispatchEvent(new Event('input', {bubbles: true}));"
            "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));",
            search_input,
            wifi_filter,
        )
        time.sleep(1)

        filtro_aplicado = _aplicar_filtro_unifi_por_coluna_wifi(drv, wifi_filter)
        if filtro_aplicado:
            time.sleep(1)
        else:
            search_input.send_keys(Keys.CONTROL, "a")
            search_input.send_keys(Keys.DELETE)
            search_input.send_keys(wifi_filter)
            search_input.send_keys(Keys.ENTER)
            time.sleep(2)

        _wait_for_text(drv, [wifi_filter, "802.1x identity", "client devices"], timeout)
        time.sleep(2)

        drv.save_screenshot(str(UNIFI_CLIENTS_IMG))
        UNIFI_CLIENTS_HTML.write_text(_html_from_named_image_base64(UNIFI_CLIENTS_IMG, title), encoding="utf-8")
        return UNIFI_CLIENTS_IMG
    finally:
        drv.quit()


def _silent_run(args: list[str], cwd: Path, timeout: int = 90) -> None:
    """Executa subprocesso silenciando stdout/stderr e levanta exceção se falhar."""
    subprocess.run(
        args,
        check=True,
        timeout=timeout,
        cwd=str(cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _gerar_print_via_headless_cli() -> None:
    """Usa Edge/Chrome headless (sem Selenium) para tirar screenshot.
    Estratégia:
      - Executa com cwd = OUTPUT_DIR_PUBLIC
      - Usa '--screenshot' sem caminho (gera 'screenshot.png' no cwd)
      - Renomeia para gps_amigo.png e gera o HTML base64
    """
    ensure_directories()
    OUTPUT_DIR_PUBLIC.mkdir(parents=True, exist_ok=True)
    GPS_HTML.parent.mkdir(parents=True, exist_ok=True)

    browser = _find_browser_exe()
    if not browser:
        raise RuntimeError("Não encontrei msedge.exe nem chrome.exe. Instale Edge ou Chrome no servidor.")

    url = GPS_CONFIG.get("url", "https://gpsamigo.com.br/login.php")

    screenshot_name = "screenshot.png"
    screenshot_path = OUTPUT_DIR_PUBLIC / screenshot_name
    # remove resíduo antigo
    try:
        if screenshot_path.exists():
            screenshot_path.unlink()
    except Exception:
        pass

    args_base = [
        browser,
        "--disable-gpu",
        "--disable-software-rasterizer",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-service-autorun",
        "--disable-logging",
        "--log-level=3",               # reduz verbosidade do browser
        "--window-size=1366,768",
        f"--user-data-dir={PUBLIC_BASE / 'browser_profile'}",
        "--screenshot",                # sem caminho: gera 'screenshot.png' no cwd
        url,
    ]

    # Tenta headless=new; se falhar, tenta o headless antigo
    try:
        _silent_run(args_base + ["--headless=new"], cwd=OUTPUT_DIR_PUBLIC, timeout=90)
    except Exception:
        _silent_run(args_base + ["--headless"], cwd=OUTPUT_DIR_PUBLIC, timeout=90)

    if not screenshot_path.exists() or screenshot_path.stat().st_size == 0:
        raise RuntimeError("Screenshot não foi gerado pelo navegador headless.")

    # Renomeia para o caminho padrão e gera o HTML base64
    try:
        if GPS_IMG.exists():
            GPS_IMG.unlink()
    except Exception:
        pass
    screenshot_path.rename(GPS_IMG)

    GPS_HTML.write_text(_html_from_image_base64(GPS_IMG), encoding="utf-8")


def gerar_print_gps_amigo(timeout: int = 30) -> None:
    """Gera o print do GPS Amigo.
    Fluxo:
      1) Tenta via Selenium (se instalado);
      2) Se não houver Selenium ou falhar, usa Edge/Chrome headless via CLI.
    """
    ensure_directories()
    OUTPUT_DIR_PUBLIC.mkdir(parents=True, exist_ok=True)
    GPS_HTML.parent.mkdir(parents=True, exist_ok=True)

    # Tenta Selenium (opcional)
    try:
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        url = GPS_CONFIG.get("url", "https://gpsamigo.com.br/login.php")

        opts = webdriver.EdgeOptions()
        opts.add_argument("--headless=new")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        opts.add_argument("--window-size=1366,768")
        opts.add_argument(f"--user-data-dir={PUBLIC_BASE / 'browser_profile'}")

        drv = webdriver.Edge(options=opts)  # Selenium Manager resolve driver automaticamente
        try:
            drv.get(url)
            WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(2)
            drv.save_screenshot(str(GPS_IMG))
            GPS_HTML.write_text(_html_from_image_base64(GPS_IMG), encoding="utf-8")
            return
        finally:
            drv.quit()
    except Exception:
        # Fallback automático sem Selenium
        _gerar_print_via_headless_cli()


def _appgate_login_fields(driver):
    from selenium.webdriver.common.by import By

    def usable(elements):
        return [element for element in elements if element.is_displayed() and element.is_enabled()]

    # The show-password control can change the type to text; identity stays the same.
    passwords = usable(driver.find_elements(By.CSS_SELECTOR, 'input#secretkey'))
    if not passwords:
        return False
    if len(passwords) != 1:
        raise RuntimeError('Formulario AppGate ambiguo; login nao enviado.')
    password_input = passwords[0]
    forms = password_input.find_elements(By.XPATH, 'ancestor::form[1]')
    scope = forms[0] if forms else driver
    username_input = None
    for selector in (
        "input#username[name='username']",
    ):
        candidates = usable(scope.find_elements(By.CSS_SELECTOR, selector))
        if len(candidates) > 1:
            raise RuntimeError('Campo de usuario AppGate ambiguo; login nao enviado.')
        if candidates:
            username_input = candidates[0]
            break
    if username_input is None:
        return False
    return scope, username_input, password_input


def _appgate_submit_login(driver, username, password, before_submit=None) -> bool:
    from selenium.webdriver.common.keys import Keys

    fields = _appgate_login_fields(driver)
    if not fields:
        return False
    scope, username_input, password_input = fields
    # Keyboard edits trigger the same input events as an interactive login.
    for element, value in ((username_input, username), (password_input, password)):
        element.click()
        element.send_keys(Keys.CONTROL, 'a')
        element.send_keys(Keys.BACKSPACE)
        element.send_keys(value)
        element.send_keys(Keys.TAB)
    # Check what the browser will submit without logging either field value.
    username_matches = username_input.get_property('value') == username
    password_matches = password_input.get_property('value') == password
    if username_matches and not password_matches:
        # Edge input events, not a DOM setter: preserve the page's login handlers.
        password_input.click()
        password_input.send_keys(Keys.CONTROL, 'a')
        password_input.send_keys(Keys.BACKSPACE)
        try:
            driver.execute_cdp_cmd('Input.insertText', {'text': password})
        except Exception:
            raise RuntimeError('Entrada alternativa da senha AppGate indisponivel; login nao enviado.') from None
        password_input.send_keys(Keys.TAB)
        username_matches = username_input.get_property('value') == username
        password_matches = password_input.get_property('value') == password
    if before_submit is not None:
        before_submit(username_matches, password_matches)
        from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
        from selenium.webdriver.support.ui import WebDriverWait
        from urllib.parse import urlsplit

        def relocated_fields(browser):
            current_fields = _appgate_login_fields(browser)
            if current_fields:
                return current_fields
            path = urlsplit(browser.current_url or '').path.lower()
            if path.startswith(('/prompt/centrally-managed-check', '/ng/system/dashboard/')):
                return True
            return False

        try:
            fields = WebDriverWait(
                driver, 5, ignored_exceptions=(StaleElementReferenceException,),
            ).until(relocated_fields)
        except TimeoutException as error:
            raise RuntimeError('Pagina mudou durante a pausa; login nao reenviado.') from error
        if fields is True:
            # Navigation already happened; let the dashboard waiter verify it.
            return True
        scope, username_input, password_input = fields
        username_matches = username_input.get_property('value') == username
        password_matches = password_input.get_property('value') == password
    if not username_matches or not password_matches:
        raise RuntimeError(
            'Preenchimento do login AppGate nao conferiu; login nao enviado. '
            f'usuario_confere={username_matches}; senha_confere={password_matches}'
        )
    try:
        submitted = driver.execute_script(
            """
            if (typeof try_login !== 'function' || typeof elm_username === 'undefined' ||
                typeof elm_secretkey === 'undefined' ||
                elm_username !== arguments[0] || elm_secretkey !== arguments[1]) {
                return 'form_not_ready';
            }
            if (typeof buf_request_in_progress !== 'undefined' && buf_request_in_progress) {
                return 'request_in_progress';
            }
            try_login();
            return 'submitted';
            """,
            username_input, password_input,
        )
    except Exception:
        raise RuntimeError('Falha ao acionar o login AppGate; nao repetir sem conferir a pagina.') from None
    if submitted != 'submitted':
        raise RuntimeError('Formulario AppGate nao pronto ou requisicao em andamento; login nao reenviado.')
    return True


def _appgate_post_login_prompt(driver) -> bool:
    from selenium.webdriver.common.by import By

    if '/prompt/centrally-managed-check' in (driver.current_url or '').lower():
        xpath = (
            "//*[self::button or self::a or self::input]"
            "[normalize-space(.)='Login Read-Only' or @value='Login Read-Only']"
        )
    else:
        # Only dismiss the FortiOS welcome dialog, never a generic confirmation.
        xpath = (
            "//*[self::div or self::section]"
            "[.//*[not(*) and starts-with(normalize-space(.), 'FortiOS ')]]"
            "//*[self::button or self::a][normalize-space(.)='OK']"
        )
    for element in driver.find_elements(By.XPATH, xpath):
        if element.is_displayed():
            if element.is_enabled():
                element.click()
            return True
    return False


def _appgate_dashboard_ready(driver) -> bool:
    from selenium.webdriver.common.by import By

    if _appgate_post_login_prompt(driver):
        return False
    if '/ng/system/dashboard/' not in (driver.current_url or '').lower():
        return False
    if any(element.is_displayed() for element in driver.find_elements(By.CSS_SELECTOR, "input[type='password']")):
        return False
    return 'dashboard' in driver.find_element(By.TAG_NAME, 'body').text.lower()


def _appgate_select_status(driver) -> bool:
    from selenium.webdriver.common.by import By

    if _appgate_post_login_prompt(driver):
        return False
    # Prefer the dashboard navigation link; support a text node inside menu items.
    for xpath in (
        "//a[contains(@href, '/ng/system/dashboard/')][normalize-space(.)='Status']",
        "//*[not(*) and normalize-space(.)='Status']",
    ):
        matches = [element for element in driver.find_elements(By.XPATH, xpath)
                   if element.is_displayed() and element.is_enabled()]
        if len(matches) == 1:
            matches[0].click()
            return True
        if len(matches) > 1:
            return False
    return False


def _appgate_status_content_ready(driver) -> bool:
    from selenium.webdriver.common.by import By
    from urllib.parse import urlsplit

    if _appgate_post_login_prompt(driver):
        return False
    # Status can navigate to a different dashboard route for this account.
    if not urlsplit(driver.current_url or '').path.lower().startswith('/ng/'):
        return False
    if any(element.is_displayed() for element in driver.find_elements(By.CSS_SELECTOR, 'input#secretkey')):
        return False
    text = driver.find_element(By.TAG_NAME, 'body').text.lower()
    return all(label in text for label in ('system information', 'hostname', 'firmware', 'uptime'))


def _appgate_failure_diagnostic(driver) -> str:
    from datetime import datetime
    from urllib.parse import urlsplit
    from selenium.webdriver.common.by import By

    stage = 'pagina_nao_identificada'
    try:
        path = urlsplit(driver.current_url or '').path.lower()
        if path.startswith('/prompt/centrally-managed-check'):
            stage = 'aviso_fortimanager'
        elif any(element.is_displayed() for element in driver.find_elements(By.CSS_SELECTOR, "input[type='password']")):
            stage = 'tela_login'
        elif '/ng/system/dashboard/' in path:
            stage = 'dashboard_nao_confirmado'
        # Do not persist DOM, URLs, query strings or field values in diagnostics.
        driver.execute_script(
            "document.querySelectorAll('input, textarea').forEach(el => { el.style.visibility = 'hidden'; });"
        )
        directory = Path(__file__).resolve().parent / 'logs'
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / ('appgate-falha-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.png')
        if driver.save_screenshot(str(image)):
            return f'Etapa: {stage}. Captura local: {image}'
    except Exception:
        pass
    return f'Etapa: {stage}. Captura de diagnostico indisponivel.'


def _appgate_pause_before_login(username_matches, password_matches):
    print(f'Antes do envio: usuario_confere={username_matches}; senha_confere={password_matches}', flush=True)
    print('No Edge, apague e redigite a senha manualmente. Nao clique em Login.', flush=True)
    input('Depois volte a este terminal e pressione Enter para conferir e enviar: ')


def gerar_print_appgate(timeout: int = 45, *, diagnostico_interativo: bool = False) -> Path:
    """Gera um print autenticado do dashboard do AppGate."""
    import sys

    if diagnostico_interativo and not sys.stdin.isatty():
        raise RuntimeError('Diagnostico AppGate exige terminal interativo.')
    ensure_directories()
    OUTPUT_DIR_PUBLIC.mkdir(parents=True, exist_ok=True)
    APPGATE_HTML.parent.mkdir(parents=True, exist_ok=True)

    url = (APPGATE_CONFIG.get("url") or "").strip()
    username = (APPGATE_CONFIG.get("username") or "admin").strip()
    password = APPGATE_CONFIG.get("password") or ""

    if not url:
        raise RuntimeError("appgate.url nao configurado no environment.json")
    if not password:
        raise RuntimeError("appgate.password nao configurado no environment.json")

    from selenium import webdriver
    from selenium.common.exceptions import TimeoutException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    opts = webdriver.EdgeOptions()
    if not diagnostico_interativo:
        opts.add_argument("--headless=new")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    opts.add_argument("--ignore-certificate-errors")
    opts.add_argument("--allow-insecure-localhost")
    opts.add_argument("--window-size=1600,1200")
    opts.add_argument(f"--user-data-dir={PUBLIC_BASE / 'browser_profile_appgate'}")
    opts.set_capability("acceptInsecureCerts", True)

    drv = webdriver.Edge(options=opts)

    try:
        drv.get(url)
        WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        time.sleep(3)

        try:
            if drv.find_elements(By.CSS_SELECTOR, "input[type='password']"):
                WebDriverWait(drv, timeout).until(
                    lambda driver: _appgate_submit_login(
                        driver, username, password,
                        before_submit=_appgate_pause_before_login if diagnostico_interativo else None,
                    )
                )
            WebDriverWait(drv, timeout).until(_appgate_dashboard_ready)
        except TimeoutException as erro:
            diagnostic = _appgate_failure_diagnostic(drv)
            raise RuntimeError("Nao foi possivel abrir o dashboard do AppGate apos o login. " + diagnostic) from erro

        try:
            WebDriverWait(drv, timeout).until(_appgate_select_status)
            WebDriverWait(drv, timeout).until(_appgate_status_content_ready)
        except TimeoutException as erro:
            diagnostic = _appgate_failure_diagnostic(drv)
            raise RuntimeError('Nao foi possivel carregar os widgets de Status do AppGate. ' + diagnostic) from erro

        time.sleep(3)
        drv.save_screenshot(str(APPGATE_IMG))
        APPGATE_HTML.write_text(_html_from_named_image_base64(APPGATE_IMG, "Firewall Rio de Janeiro"), encoding="utf-8")
        return APPGATE_IMG
    finally:
        drv.quit()


def _month_abbr_pt(month: int) -> str:
    months = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
    return months[month - 1]


def _saturno_output_dir(base_dir: Path, now: datetime) -> Path:
    month_dir = _month_abbr_pt(now.month)
    return base_dir / f"{now.year}" / month_dir / f"{now.day:02d}"


def _click_by_text(drv, text: str) -> bool:
    script = """
    const text = arguments[0].toLowerCase();
    const elements = Array.from(document.querySelectorAll('button, a, div, span, li, label'));
    for (const el of elements) {
        const t = (el.innerText || '').trim().toLowerCase();
        if (t === text) { el.click(); return true; }
    }
    return false;
    """
    return bool(drv.execute_script(script, text))


def _find_input(drv, xpaths: list[str]):
    from selenium.webdriver.common.by import By
    for xpath in xpaths:
        try:
            return drv.find_element(By.XPATH, xpath)
        except Exception:
            continue
    return None


def _wait_for_text(drv, texts: list[str], timeout: int):
    from selenium.webdriver.support.ui import WebDriverWait

    lowered = [t.lower() for t in texts]

    def _predicate(_):
        body = (drv.page_source or "").lower()
        return any(t in body for t in lowered)

    WebDriverWait(drv, timeout).until(_predicate)


def _capture_step(drv, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    drv.save_screenshot(str(path))


def _click_saturno_tab(drv, tab_name: str) -> bool:
    """Alterna entre as abas WI-FI e DIRETORIA do portal SATURNO."""
    tab_name = (tab_name or "").strip().lower()

    script = """
    const tabName = arguments[0];
    const normalize = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();

    const clickIfFound = (selectors) => {
        for (const selector of selectors) {
            const elements = Array.from(document.querySelectorAll(selector));
            for (const el of elements) {
                const text = normalize(el.innerText || el.textContent);
                if (text === tabName) {
                    el.click();
                    return true;
                }
            }
        }
        return false;
    };

    if (tabName === 'wi-fi' || tabName === 'wifi') {
        const wifiButton = document.querySelector('.switcher-login');
        if (wifiButton) {
            wifiButton.click();
            return true;
        }
    }

    if (tabName === 'diretoria') {
        const diretoriaButton = document.querySelector('.switcher-signup');
        if (diretoriaButton) {
            diretoriaButton.click();
            return true;
        }
    }

    return clickIfFound(['button', 'a', 'div', 'span', 'li', 'label']);
    """

    return bool(drv.execute_script(script, tab_name))


def _wait_for_saturno_tab(drv, tab_name: str, timeout: int):
    from selenium.webdriver.support.ui import WebDriverWait

    tab_name = (tab_name or "").strip().lower()

    def _predicate(_):
        body = (drv.page_source or "").lower()
        if tab_name in {"wi-fi", "wifi"}:
            return "cpf" in body and "data nascimento" in body
        if tab_name == "diretoria":
            return "login" in body and "senha" in body
        return False

    WebDriverWait(drv, timeout).until(_predicate)


def gerar_print_saturno_portal(timeout: int = 30) -> list[Path]:
    """Gera 3 prints do portal SATURNO: WI-FI, DIRETORIA e aprovação do WI-FI."""
    ensure_directories()

    url = SATURNO_PORTAL.get("url") or ""
    cpf = SATURNO_PORTAL.get("cpf") or ""
    data_nascimento = SATURNO_PORTAL.get("data_nascimento") or ""

    if not url or not cpf or not data_nascimento:
        raise RuntimeError("saturno_portal.url/cpf/data_nascimento nao configurados no environment.json")

    now = datetime.now()
    out_dir = _saturno_output_dir(SATURNO_OUTPUT_BASE, now)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Selenium e Edge headless (necessario para preencher o formulario)
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    opts = webdriver.EdgeOptions()
    opts.add_argument("--headless=new")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    opts.add_argument("--window-size=1366,768")
    opts.add_argument(f"--user-data-dir={PUBLIC_BASE / 'browser_profile_saturno'}")

    drv = webdriver.Edge(options=opts)
    paths = []

    try:
        drv.get(url)
        WebDriverWait(drv, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        time.sleep(2)

        if not _click_saturno_tab(drv, "wi-fi"):
            raise RuntimeError("Nao foi possivel abrir a aba WI-FI do portal SATURNO")
        _wait_for_saturno_tab(drv, "wi-fi", timeout)
        time.sleep(1)

        wifi_path = out_dir / "saturno_wifi.png"
        _capture_step(drv, wifi_path)
        paths.append(wifi_path)

        if not _click_saturno_tab(drv, "diretoria"):
            raise RuntimeError("Nao foi possivel abrir a aba DIRETORIA do portal SATURNO")
        _wait_for_saturno_tab(drv, "diretoria", timeout)
        time.sleep(1)

        diretoria_path = out_dir / "saturno_diretoria.png"
        _capture_step(drv, diretoria_path)
        paths.append(diretoria_path)

        if not _click_saturno_tab(drv, "wi-fi"):
            raise RuntimeError("Nao foi possivel retornar para a aba WI-FI do portal SATURNO")
        _wait_for_saturno_tab(drv, "wi-fi", timeout)
        time.sleep(1)

        cpf_input = _find_input(drv, [
            "//input[contains(@placeholder,'CPF') or contains(@aria-label,'CPF') or contains(translate(@name,'CPF','cpf'),'cpf') or contains(translate(@id,'CPF','cpf'),'cpf')]",
        ])
        data_input = _find_input(drv, [
            "//input[contains(@placeholder,'Nascimento') or contains(@placeholder,'Data') or contains(translate(@name,'DATA','data'),'data') or contains(translate(@id,'DATA','data'),'data')]",
        ])

        if not cpf_input or not data_input:
            raise RuntimeError("Campos de CPF/Data nao encontrados na aba WI-FI do Saturno")

        cpf_input.clear()
        cpf_input.send_keys(cpf)
        data_input.clear()
        data_input.send_keys(data_nascimento)

        try:
            termos = _find_input(drv, [
                "//label[contains(translate(.,'TERMO','termo'),'termo')]//input[@type='checkbox']",
                "//input[@type='checkbox']",
            ])
            if termos and not termos.is_selected():
                termos.click()
        except Exception:
            pass

        try:
            botao = drv.find_element(By.XPATH, "//button[contains(.,'Conectar') or contains(.,'CONECTAR')]")
            botao.click()
        except Exception:
            if not _click_by_text(drv, "conectar"):
                raise RuntimeError("Nao foi possivel clicar no botao Conectar da aba WI-FI")

        _wait_for_text(drv, ["aguardando", "aprovação", "aprovacao", "solicitação foi enviada", "solicitacao foi enviada"], timeout)
        time.sleep(1)

        aprovacao_path = out_dir / "saturno_wifi_aprovacao.png"
        _capture_step(drv, aprovacao_path)
        paths.append(aprovacao_path)

        return paths
    finally:
        drv.quit()


if __name__ == "__main__":
    ensure_gps_placeholder()
    gerar_print_gps_amigo()
    print("OK - print gerado em:")
    print("  ", GPS_IMG)
    print("  ", GPS_HTML)

    # Gera print do Rede Universo
    try:
        gerar_print_rede_universo()
        print("OK - print Rede Universo gerado em:")
        print("  ", OUTPUT_DIR_PUBLIC / "public" / "rede_universo.png")
        print("  ", OUTPUT_DIR_PUBLIC / "public" / "rede_universo.html")
    except Exception as e:
        print("Falha ao gerar print Rede Universo:", e)
