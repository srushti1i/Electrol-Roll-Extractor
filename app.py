from flask import Flask, render_template, request, jsonify
import threading
import os

app = Flask(__name__)

DISTRICTS = {
    "B.B.M.P (Central)": "S1031",
    "B.B.M.P (North)": "S1032",
    "B.B.M.P (South)": "S1033",
    "Bagalkot": "S1002",
    "Bangalore Rural": "S1022",
    "Bangalore Urban": "S1034",
    "Belgaum": "S1001",
    "Bellary": "S1012",
    "Bidar": "S1005",
    "Shimoga": "S1015",
}

YEARS = ["2025", "2024"]
ROLL_TYPE = "S10-{year}-FIR"

crawler_status = {"running": False, "message": ""}

def run_crawler(download_dir, district_code, year):
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.support.ui import WebDriverWait, Select
    from selenium.webdriver.support import expected_conditions as EC
    import time

    roll_type = f"S10-{year}-FIR"

    if not os.path.exists(download_dir):
        os.makedirs(download_dir)

    options = Options()
    options.add_experimental_option("prefs", {
        "download.default_directory": download_dir,
        "download.prompt_for_download": False,
        "plugins.always_open_pdf_externally": True
    })

    driver = webdriver.Chrome(options=options)
    wait = WebDriverWait(driver, 30)

    crawler_status["message"] = "Opening voter portal..."
    driver.get("https://voters.eci.gov.in/download-eroll?stateCode=S10")
    time.sleep(3)

    Select(driver.find_element(By.NAME, "revyear")).select_by_visible_text(year)
    time.sleep(1)
    Select(driver.find_element(By.NAME, "roleType")).select_by_value(roll_type)
    time.sleep(1)
    Select(driver.find_element(By.NAME, "district")).select_by_value(district_code)
    time.sleep(2)

    crawler_status["message"] = "Dropdowns filled. Select constituency in browser, solve CAPTCHA, then click the green button."

    def inject_button(label="🚀 Start Downloading"):
        driver.execute_script(f"""
            var old = document.getElementById('seleniumTriggerBtn');
            if (old) old.remove();
            var btn = document.createElement('button');
            btn.id = 'seleniumTriggerBtn';
            btn.innerText = '{label}';
            btn.style.cssText = `
                position: fixed;
                bottom: 30px;
                right: 30px;
                z-index: 99999;
                background: #22c55e;
                color: white;
                border: none;
                padding: 14px 24px;
                font-size: 16px;
                font-weight: bold;
                border-radius: 8px;
                cursor: pointer;
                box-shadow: 0 4px 12px rgba(0,0,0,0.3);
            `;
            btn.onclick = function() {{
                btn.innerText = '⏳ Working...';
                btn.style.background = '#888';
                window.__seleniumTrigger = true;
            }};
            document.body.appendChild(btn);
            window.__seleniumTrigger = false;
        """)

    def wait_for_button_click():
        while True:
            triggered = driver.execute_script("return window.__seleniumTrigger === true;")
            if triggered:
                break
            time.sleep(0.5)

    inject_button("🚀 Select Constituency + Solve CAPTCHA, then click here")

    wait_for_button_click()

    page = 1
    while True:
        crawler_status["message"] = f"Processing page {page}..."

        try:
            wait.until(EC.presence_of_element_located((By.ID, "selectAll")))
        except:
            pass
        time.sleep(2)

        try:
            select_all = driver.find_element(By.ID, "selectAll")
            driver.execute_script("arguments[0].click();", select_all)
        except Exception as e:
            crawler_status["message"] = f"⚠️ Select All failed on page {page}: {e}"

        try:
            download_btn = driver.find_element(By.CSS_SELECTOR, "button.btn.btn-block.submit")
            driver.execute_script("arguments[0].click();", download_btn)
        except Exception as e:
            crawler_status["message"] = f"⚠️ Download failed on page {page}: {e}"

        # Wait for modal to close
        time.sleep(3)
        try:
            wait.until(EC.invisibility_of_element_located((By.CSS_SELECTOR, ".modal, [class*='modal'], [class*='progress']")))
        except:
            time.sleep(10)

        # Check for next page
        next_buttons = driver.find_elements(By.CSS_SELECTOR, "button.control-btn")
        next_btn = None
        for btn in next_buttons:
            if btn.text.strip() == ">":
                next_btn = btn
                break

        if next_btn and next_btn.is_enabled():
            driver.execute_script("arguments[0].click();", next_btn)
            page += 1
            time.sleep(3)
            inject_button(f"🚀 Solve CAPTCHA then click (Page {page})")
            crawler_status["message"] = f"Page {page} ready — solve CAPTCHA and click the green button."
            wait_for_button_click()
        else:
            crawler_status["message"] = f"✅ All done! Downloaded PDFs saved to: {download_dir}"
            crawler_status["running"] = False
            break

    driver.quit()

@app.route("/")
def index():
    return render_template("index.html", districts=DISTRICTS, years=YEARS)

@app.route("/start", methods=["POST"])
def start():
    if crawler_status["running"]:
        return jsonify({"error": "Crawler already running"}), 400

    data = request.json
    download_dir = data.get("download_dir", "").strip()
    district_code = data.get("district_code", "").strip()
    year = data.get("year", "").strip()

    if not download_dir or not district_code or not year:
        return jsonify({"error": "All fields are required"}), 400

    crawler_status["running"] = True
    crawler_status["message"] = "Starting..."

    thread = threading.Thread(target=run_crawler, args=(download_dir, district_code, year))
    thread.daemon = True
    thread.start()

    return jsonify({"success": True})

@app.route("/status")
def status():
    return jsonify(crawler_status)

if __name__ == "__main__":
    app.run(debug=False, port=5000)