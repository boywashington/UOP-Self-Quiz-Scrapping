#!/usr/bin/env python3
"""
UoPeople D2L Brightspace - Attempted Quiz Scraper
--------------------------------------------------
Logs into your own UoPeople student portal account, opens the "attempted
quizzes" list for a given course + week, walks through every "Attempt N"
review page, extracts the MCQ/True-False questions (with the option that
is marked as the correct answer), de-duplicates repeated questions across
attempts, and saves everything into a nicely formatted study PDF.

Output filename format example:
"BUS-1102_Week_1-8_GQ-3_GQ-4_GQ-6_RQ.pdf"
"""

import re
import os
import sys
import time
import getpass
import html as html_lib
from dataclasses import dataclass, field
from typing import List, Dict
from urllib.parse import urlparse, parse_qs

from bs4 import BeautifulSoup

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Flowable,
    KeepTogether
)

BASE_URL = "https://learn.uopeople.edu"
LOGIN_URL = f"{BASE_URL}/d2l/login"

# Add/edit courses here as needed.
COURSES = [
    {"label": "BUS-2204 Personal Finance", "short_code": "BUS-2204", "course_code": "22164", "week1_qi": 13689},
    {"label": "CS-4407  Data Mining & Machine Learning", "short_code": "CS-4407", "course_code": "22431", "week1_qi": 14246},
]

PAGE_LOAD_TIMEOUT = 40


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Option:
    text: str
    correct: bool = False


@dataclass
class Question:
    text: str
    options: List[Option] = field(default_factory=list)
    source: str = ""  # e.g. "Week 1 - Attempt 3"

    def dedup_key(self):
        norm_q = re.sub(r"\s+", " ", self.text).strip().lower()
        norm_opts = tuple(sorted(
            re.sub(r"\s+", " ", o.text).strip().lower() for o in self.options
        ))
        return (norm_q, norm_opts)


# --------------------------------------------------------------------------
# Browser setup
# --------------------------------------------------------------------------

def make_driver(headless: bool = False) -> webdriver.Chrome:
    options = Options()
    options.page_load_strategy = "eager"
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--window-size=1400,500")
    options.add_argument("--window-position=70,0")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
    return driver


def safe_get(driver: webdriver.Chrome, url: str):
    try:
        driver.get(url)
    except TimeoutException:
        try:
            driver.execute_script("window.stop();")
        except Exception:
            pass


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------

def login(driver: webdriver.Chrome, username: str, password: str) -> bool:
    """
    Sign in to Brightspace with flexible selectors and useful diagnostics.

    The login page can be customized by the institution. If its form cannot
    be identified, leave the browser open so the user can complete login
    manually (including any SSO/MFA challenge).
    """
    safe_get(driver, LOGIN_URL)
    wait = WebDriverWait(driver, 25)

    def visible_elements(css_selector):
        return [
            element for element in driver.find_elements(By.CSS_SELECTOR, css_selector)
            if element.is_displayed() and element.is_enabled()
        ]

    def page_diagnostics():
        print(f"  Current URL: {driver.current_url}")
        print(f"  Page title: {driver.title}")
        try:
            visible_inputs = []
            for element in driver.find_elements(By.CSS_SELECTOR, "input"):
                if element.is_displayed():
                    visible_inputs.append({
                        "type": element.get_attribute("type"),
                        "name": element.get_attribute("name"),
                        "id": element.get_attribute("id"),
                        "placeholder": element.get_attribute("placeholder"),
                    })
            print(f"  Visible input fields: {visible_inputs}")
        except Exception:
            pass

        try:
            body_text = driver.find_element(By.TAG_NAME, "body").text
            lines = [line.strip() for line in body_text.splitlines() if line.strip()]
            if lines:
                print("  Page message: " + " | ".join(lines[:8])[:700])
        except Exception:
            pass

    # First try common Brightspace and institution-customized field selectors.
    username_selectors = [
        (By.ID, "userName"),
        (By.NAME, "userName"),
        (By.NAME, "username"),
        (By.CSS_SELECTOR, "input[autocomplete='username']"),
        (By.CSS_SELECTOR, "input[type='email']"),
        (By.CSS_SELECTOR, "input[type='text']"),
    ]
    password_selectors = [
        (By.ID, "password"),
        (By.NAME, "password"),
        (By.CSS_SELECTOR, "input[autocomplete='current-password']"),
        (By.CSS_SELECTOR, "input[type='password']"),
    ]

    user_field = None
    pass_field = None

    try:
        wait.until(
            lambda d: any(
                e.is_displayed()
                for selector in password_selectors
                for e in d.find_elements(*selector)
            ) or any(
                e.is_displayed()
                for selector in username_selectors
                for e in d.find_elements(*selector)
            )
        )
    except TimeoutException:
        pass

    for selector in username_selectors:
        matches = visible_elements(
            selector[1] if selector[0] == By.CSS_SELECTOR
            else f"#{selector[1]}" if selector[0] == By.ID
            else f"input[name='{selector[1]}']"
        )
        if matches:
            user_field = matches[0]
            break

    for selector in password_selectors:
        if selector[0] == By.CSS_SELECTOR:
            matches = visible_elements(selector[1])
        elif selector[0] == By.ID:
            matches = [
                e for e in driver.find_elements(By.ID, selector[1])
                if e.is_displayed() and e.is_enabled()
            ]
        else:
            matches = [
                e for e in driver.find_elements(By.NAME, selector[1])
                if e.is_displayed() and e.is_enabled()
            ]
        if matches:
            pass_field = matches[0]
            break

    if user_field is None or pass_field is None:
        print("  The expected username/password form was not detected.")
        page_diagnostics()
        print(
            "\n  Please complete the login manually in the opened Chrome "
            "window (including SSO or verification, if requested)."
        )
        input("  After reaching your course/home page, press Enter here...")
        return "/d2l/login" not in driver.current_url.lower()

    try:
        user_field.clear()
        user_field.send_keys(username)
        pass_field.clear()
        pass_field.send_keys(password)

        # Prefer the submit control belonging to the same form.
        login_btn = None
        try:
            form = pass_field.find_element(By.XPATH, "./ancestor::form[1]")
            buttons = form.find_elements(
                By.CSS_SELECTOR,
                "button[type='submit'], input[type='submit'], button"
            )
            for button in buttons:
                if button.is_displayed() and button.is_enabled():
                    label = (
                        (button.text or "") + " " +
                        (button.get_attribute("value") or "") + " " +
                        (button.get_attribute("aria-label") or "")
                    ).strip().lower()
                    if not label or any(
                        word in label for word in ("log in", "login", "sign in")
                    ):
                        login_btn = button
                        break
        except NoSuchElementException:
            pass

        if login_btn is not None:
            login_btn.click()
        else:
            # Submit the form containing the password field. This avoids
            # relying on a generated Brightspace element ID.
            pass_field.submit()

    except Exception as exc:
        print(f"  Could not submit the login form: {type(exc).__name__}: {exc}")
        page_diagnostics()
        return False

    # Wait for a redirect, an authentication error, or the password form to
    # disappear (for example, when an MFA/SSO step is presented).
    def login_transition(d):
        if "/d2l/login" not in d.current_url.lower():
            return True

        password_still_visible = any(
            e.is_displayed()
            for e in d.find_elements(By.CSS_SELECTOR, "input[type='password']")
        )
        body = ""
        try:
            body = d.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:
            pass

        error_terms = (
            "incorrect", "invalid", "unable to log in", "login failed",
            "authentication failed", "does not match"
        )
        return (not password_still_visible) or any(
            term in body for term in error_terms
        )

    try:
        wait.until(login_transition)
    except TimeoutException:
        pass

    time.sleep(1.5)

    current_url = driver.current_url.lower()
    password_still_visible = any(
        e.is_displayed()
        for e in driver.find_elements(By.CSS_SELECTOR, "input[type='password']")
    )

    if "/d2l/login" not in current_url:
        return True

    if password_still_visible:
        print("  Brightspace is still showing the password form.")
        print("  The portal may have rejected the credentials or displayed an error.")
        page_diagnostics()
        return False

    # A second step may be required (SSO, MFA, or a password/security prompt).
    print("  An additional authentication step may be required.")
    page_diagnostics()
    print(
        "\n  Complete the verification/sign-in step in Chrome. "
        "Do not enter your password into this console."
    )
    input("  After authentication finishes, press Enter here...")
    return "/d2l/login" not in driver.current_url.lower()



# --------------------------------------------------------------------------
# Quiz list page -> attempt links & dynamic quiz discovery
# --------------------------------------------------------------------------

def get_attempt_links(driver: webdriver.Chrome, course_code: str, qi: int) -> List[str]:
    url = (f"{BASE_URL}/d2l/lms/quizzing/user/quiz_submissions.d2l"
           f"?qi={qi}&ou={course_code}")
    safe_get(driver, url)

    wait = WebDriverWait(driver, 20)
    try:
        wait.until(EC.presence_of_element_located((By.PARTIAL_LINK_TEXT, "Attempt")))
    except TimeoutException:
        pass

    if driver.find_elements(By.ID, "userName"):
        raise RuntimeError("Session appears to be logged out while fetching "
                            f"quiz list page (qi={qi}). Login may have expired.")

    soup = BeautifulSoup(driver.page_source, "html.parser")

    links = []
    for a in soup.find_all("a", href=True):
        if re.match(r"^\s*Attempt\s+\d+\s*$", a.get_text()):
            href = a["href"]
            links.append(href if href.startswith("http") else BASE_URL + href)

    return links


def find_extra_quizzes(driver: webdriver.Chrome, course_code: str) -> List[Dict]:
    """
    Dynamically scans the course's quiz list page for all quizzes containing
    phrases like 'Graded Quiz' (Unit 3, 4, 6, etc.) or 'Review Quiz'.
    Extracts their quiz title and submission QI ID.
    """
    url = f"{BASE_URL}/d2l/lms/quizzing/user/quizzes_list.d2l?ou={course_code}"
    safe_get(driver, url)

    wait = WebDriverWait(driver, 20)
    try:
        wait.until(EC.presence_of_element_located((By.PARTIAL_LINK_TEXT, "Quiz")))
    except TimeoutException:
        pass

    if driver.find_elements(By.ID, "userName"):
        raise RuntimeError("Session appears to be logged out while fetching "
                            "the quiz list page. Login may have expired.")

    soup = BeautifulSoup(driver.page_source, "html.parser")
    found_quizzes = []
    seen_qis = set()

    for tr in soup.find_all("tr"):
        if tr.find("th"):
            continue

        tds = tr.find_all("td")
        if len(tds) < 2:
            continue

        name_link = tds[0].find("a")
        if not name_link:
            continue

        quiz_name = re.sub(r"\s+", " ", name_link.get_text()).strip()

        # Match any quiz containing phrases like "Graded Quiz" or "Review Quiz"
        is_graded = bool(re.search(r"graded\s+quiz", quiz_name, re.IGNORECASE))
        is_review = bool(re.search(r"review\s+quiz", quiz_name, re.IGNORECASE))

        if not (is_graded or is_review):
            continue

        # Look for submission link in the Evaluation / Status column (tds[1])
        status_link = tds[1].find("a", href=True)
        qi = None

        if status_link:
            qi_vals = parse_qs(urlparse(status_link["href"]).query).get("qi")
            if qi_vals:
                qi = int(qi_vals[0])

        # Fallback to name link if status column does not contain the qi query
        if qi is None and name_link.has_attr("href"):
            qi_vals = parse_qs(urlparse(name_link["href"]).query).get("qi")
            if qi_vals:
                qi = int(qi_vals[0])

        if qi is None:
            print(f"  '{quiz_name}' found, but no submission link/attempts available - skipping.")
            continue

        if qi in seen_qis:
            continue
        seen_qis.add(qi)

        found_quizzes.append({
            "name": quiz_name,
            "qi": qi
        })

    # Sort found quizzes: Graded Quizzes ordered by unit number, followed by Review Quiz
    def sort_quiz_key(item: Dict):
        name = item["name"]
        if re.search(r"graded\s+quiz", name, re.IGNORECASE):
            num = re.search(r"\d+", name)
            return (0, int(num.group(0)) if num else 0)
        if re.search(r"review\s+quiz", name, re.IGNORECASE):
            return (1, 0)
        return (2, name)

    found_quizzes.sort(key=sort_quiz_key)
    return found_quizzes


def scrape_quiz_attempts(driver: webdriver.Chrome, course_code: str, qi: int,
                          label_prefix: str, all_questions: List[Question],
                          seen_keys: set) -> int:
    attempt_links = get_attempt_links(driver, course_code, qi)
    if not attempt_links:
        return 0

    print(f"  Found {len(attempt_links)} attempts.")
    for i, link in enumerate(attempt_links, start=1):
        label = f"{label_prefix} - Attempt {i}"
        print(f"    Scraping {label}...")
        try:
            qs = parse_attempt_page(driver, link, label)
        except Exception as e:
            print(f"      Failed to parse {label}: {e}")
            continue

        for q in qs:
            key = q.dedup_key()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            all_questions.append(q)

    return len(attempt_links)


# --------------------------------------------------------------------------
# Attempt review page -> questions
# --------------------------------------------------------------------------

def clean_html_fragment(raw_html: str) -> str:
    if raw_html is None:
        return ""
    unescaped = html_lib.unescape(raw_html)
    text = BeautifulSoup(unescaped, "html.parser").get_text(separator=" ")
    return re.sub(r"\s+", " ", text).strip()


def parse_attempt_html(page_html: str, source_label: str) -> List[Question]:
    soup = BeautifulSoup(page_html, "html.parser")
    questions: List[Question] = []

    anchors = soup.find_all("a", id=re.compile(r"^Q\d+$"))

    for anchor in anchors:
        options_table = anchor.find_next("table", class_="d_t")
        if options_table is None:
            continue

        question_text = None
        for el in anchor.next_elements:
            if el is options_table:
                break
            if getattr(el, "name", None) == "d2l-html-block" and not el.has_attr("inline"):
                question_text = clean_html_fragment(el.get("html", ""))
                break

        if not question_text:
            continue

        options: List[Option] = []
        for row in options_table.find_all("tr"):
            html_block = row.find("d2l-html-block", attrs={"inline": True})
            if html_block is None:
                continue
            option_text = clean_html_fragment(html_block.get("html", ""))
            if not option_text:
                continue

            is_correct = bool(
                row.find(attrs={"alt": "Correct Response"}) or
                row.find(attrs={"alt": "Correct Answer"})
            )
            options.append(Option(text=option_text, correct=is_correct))

        if options:
            questions.append(Question(text=question_text, options=options, source=source_label))

    return questions


def parse_attempt_page(driver: webdriver.Chrome, url: str, source_label: str) -> List[Question]:
    safe_get(driver, url)
    wait = WebDriverWait(driver, 20)
    try:
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "a[id^='Q']")))
    except TimeoutException:
        pass

    if driver.find_elements(By.ID, "userName"):
        raise RuntimeError("Session appears to be logged out while fetching "
                            f"attempt page: {url}")

    return parse_attempt_html(driver.page_source, source_label)


# --------------------------------------------------------------------------
# PDF generation
# --------------------------------------------------------------------------

class Bullet(Flowable):
    """Draws a small empty or filled circle, used as an answer-option marker."""

    def __init__(
        self,
        filled: bool = False,
        diameter: float = 2.2 * mm,
        y_offset: float = -1.2 * mm,
    ):
        super().__init__()
        self.filled = filled
        self.diameter = diameter
        self.width = diameter
        self.height = diameter
        self.y_offset = y_offset

    def draw(self):
        c = self.canv
        r = self.diameter / 2
        c.setLineWidth(1.1)
        c.setStrokeColor(colors.black)

        y_center = r + self.y_offset

        if self.filled:
            c.setFillColor(colors.black)
            c.circle(r, y_center, r, stroke=1, fill=1)
        else:
            c.setFillColor(colors.white)
            c.circle(r, y_center, r, stroke=1, fill=0)


NUM_COL_WIDTH = 9 * mm
BULLET_COL_WIDTH = 2.2 * mm + 2
OPTION_TEXT_GAP = 5
SPACE_BEFORE_QUESTION = 8


def build_pdf(questions: List[Question], output_path: str, title: str):
    styles = getSampleStyleSheet()
    num_style = ParagraphStyle(
        "NumStyle", parent=styles["Heading3"],
        fontSize=11.5, leading=15,
    )
    q_style = ParagraphStyle(
        "QuestionStyle", parent=styles["Heading3"],
        spaceAfter=6, fontSize=11.5, leading=15,
    )
    opt_style = ParagraphStyle(
        "OptionStyle", parent=styles["BodyText"],
        fontSize=10.5, leading=12,
    )
    opt_style_correct = ParagraphStyle(
        "OptionStyleCorrect", parent=opt_style,
        textColor=colors.HexColor("#1a7f37"), fontName="Helvetica-Bold",
    )
    title_style = ParagraphStyle(
        "TitleStyle", parent=styles["Title"],
        textColor=colors.HexColor("#1d4ed8"),
    )

    doc = SimpleDocTemplate(
        output_path, pagesize=A4,
        topMargin=20 * mm, bottomMargin=20 * mm,
        leftMargin=20 * mm, rightMargin=20 * mm,
    )

    story = []
    story.append(Paragraph(title, title_style))
    story.append(Spacer(1, 6 * mm))

    for idx, q in enumerate(questions, start=1):
        if idx > 1:
            story.append(Spacer(1, SPACE_BEFORE_QUESTION))

        block = []

        q_table = Table(
            [[Paragraph(f"{idx}.", num_style), Paragraph(q.text, q_style)]],
            colWidths=[NUM_COL_WIDTH, None],
        )
        q_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        block.append(q_table)

        rows = []
        for opt in q.options:
            style = opt_style_correct if opt.correct else opt_style
            rows.append(["", Bullet(filled=opt.correct), Paragraph(opt.text, style)])

        opt_table = Table(
            rows, colWidths=[NUM_COL_WIDTH, BULLET_COL_WIDTH, None]
        )
        opt_table.setStyle(
            TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (1, 0), (1, -1), "LEFT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("LEFTPADDING", (2, 0), (2, -1), OPTION_TEXT_GAP),
                ("TOPPADDING", (0, 0), (-1, -1), 0.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0.5),
            ])
        )
        block.append(opt_table)
        story.append(KeepTogether(block))

    doc.build(story)


# --------------------------------------------------------------------------
# Helpers for Formatting Output Filenames
# --------------------------------------------------------------------------

def format_weeks_str(weeks: List[int]) -> str:
    """Formats list of weeks into concatenated hyphenated ranges (e.g. Week_1-8, Week_1-3, Week_5-8)."""
    if not weeks:
        return ""
    weeks = sorted(list(set(weeks)))
    ranges = []
    start = weeks[0]
    end = weeks[0]

    for w in weeks[1:]:
        if w == end + 1:
            end = w
        else:
            ranges.append(f"{start}-{end}" if start != end else f"{start}")
            start = w
            end = w
    ranges.append(f"{start}-{end}" if start != end else f"{start}")

    return "Week_" + "_".join(ranges)


def abbreviate_quiz_name(name: str) -> str:
    """Converts quiz names into standard short abbreviations (e.g., Graded Quiz Unit 4 -> GQ-4, Review Quiz -> RQ)."""
    m = re.search(r"Graded\s+Quiz(?:\s+Unit)?\s*(\d+)", name, re.IGNORECASE)
    if m:
        return f"GQ-{m.group(1)}"
    m = re.search(r"Unit\s*(\d+)\s+Graded\s+Quiz", name, re.IGNORECASE)
    if m:
        return f"GQ-{m.group(1)}"
    if re.search(r"Graded\s+Quiz", name, re.IGNORECASE):
        num_m = re.search(r"\d+", name)
        return f"GQ-{num_m.group(0)}" if num_m else "GQ"
    if re.search(r"Review\s+Quiz", name, re.IGNORECASE):
        return "RQ"
    m = re.search(r"Self[\s-]Quiz(?:\s+Unit)?\s*(\d+)", name, re.IGNORECASE)
    if m:
        return f"SQ-{m.group(1)}"
    
    words = name.split()
    if len(words) > 1:
        return "".join(w[0].upper() for w in words if w)
    return name.replace(" ", "_")


# --------------------------------------------------------------------------
# Main Execution
# --------------------------------------------------------------------------

def choose_course() -> dict:
    print()
    for i, course in enumerate(COURSES, start=1):
        print(f"{i}. {course['label']}")
    while True:
        choice = input("\nChoose which course (" +
                        ", ".join(str(i) for i in range(1, len(COURSES) + 1)) +
                        "): ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(COURSES):
            return COURSES[int(choice) - 1]
        print(f"Please enter a number between 1 and {len(COURSES)}.")


def main():
    print("\n=== UoPeople Attempted Quiz Scraper ===\n")
    username = input("Username (UoPeople ID): ").strip()
    password = getpass.getpass("Password: ")

    course = choose_course()
    course_code = course["course_code"]
    week1_qi = course["week1_qi"]
    short_code = course["short_code"]

    print("\nLaunching browser...")
    try:
        driver = make_driver(headless=False)
    except Exception as e:
        print(f"Could not start Chrome via Selenium: {e}")
        print("Make sure Google Chrome is installed on this machine.")
        sys.exit(1)

    all_questions: List[Question] = []
    seen_keys = set()
    weeks_scraped: List[int] = []
    extra_quizzes_scraped: List[str] = []

    try:
        print("Logging in...")
        if not login(driver, username, password):
            print("Login failed. Please check your username and password.")
            sys.exit(1)
        print("Login successful.")

        # 1. Weekly Self-Quizzes
        for week in range(1, 9):
            qi = week1_qi + (week - 1)
            print(f"\nWeek {week} {short_code}: fetching list of attempted quizzes...")
            try:
                n = scrape_quiz_attempts(driver, course_code, qi, f"Week {week}",
                                          all_questions, seen_keys)
            except Exception as e:
                print(f"  Could not read quiz list for week {week}: {e}")
                continue

            if n == 0:
                print(f"  No attempts found for week {week}.")
                continue

            weeks_scraped.append(week)

        # 2. Dynamic discovery of all Graded Quizzes and Review Quizzes
        print(f"\nScanning quiz list page for Graded Quizzes and Review Quizzes ({short_code})...")
        try:
            extra_quizzes = find_extra_quizzes(driver, course_code)
        except Exception as e:
            print(f"  Could not read the quiz list page: {e}")
            extra_quizzes = []

        if not extra_quizzes:
            print("  No graded quizzes or review quizzes with recorded attempts found.")

        for quiz_info in extra_quizzes:
            quiz_name = quiz_info["name"]
            qi = quiz_info["qi"]
            print(f"\n{quiz_name} {short_code} (qi={qi}): fetching list of attempted quizzes...")
            try:
                n = scrape_quiz_attempts(driver, course_code, qi, quiz_name,
                                          all_questions, seen_keys)
            except Exception as e:
                print(f"  Could not read quiz list for '{quiz_name}': {e}")
                continue

            if n == 0:
                print(f"  No attempts found for '{quiz_name}'.")
                continue

            extra_quizzes_scraped.append(quiz_name)
    finally:
        driver.quit()

    if not all_questions:
        print("\nNo questions were collected. Nothing to save.")
        sys.exit(0)

    # Document header title:
    # Row 1: Course Label (e.g., "BUS-1102 Basic Accounting")
    # Row 2: Weeks and Abbreviated Quizzes (e.g., "Week 1, 2, 3, 4, 5 + GQ-4")
    row1 = course["label"]
    second_row_parts = []
    if weeks_scraped:
        second_row_parts.append(f"Week {', '.join(str(w) for w in sorted(weeks_scraped))}")
    if extra_quizzes_scraped:
        second_row_parts.extend([abbreviate_quiz_name(q) for q in extra_quizzes_scraped])

    row2 = " + ".join(second_row_parts)
    title = f"{row1}<br/>{row2}" if row2 else row1

    # Construct output filename (e.g., "BUS-1102_Week_1-8_GQ-3_GQ-4_GQ-6_RQ.pdf")
    file_parts = [short_code]
    week_part = format_weeks_str(weeks_scraped)
    if week_part:
        file_parts.append(week_part)
    file_parts.extend([abbreviate_quiz_name(q) for q in extra_quizzes_scraped])

    filename = "_".join(file_parts) + ".pdf"
    script_dir = os.path.dirname(os.path.abspath(__file__))
    output_path = os.path.join(script_dir, filename)

    print(f"\nCollected {len(all_questions)} unique questions. Building PDF...")
    build_pdf(all_questions, output_path, title)
    print(f"PDF Saved: {output_path}\n")


if __name__ == "__main__":
    main()