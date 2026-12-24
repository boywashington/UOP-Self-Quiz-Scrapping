#!/usr/bin/env python3
"""
UoPeople D2L Brightspace - Attempted Quiz Scraper
--------------------------------------------------
Logs into your own UoPeople student portal account, opens the "attempted
quizzes" list for a given course + week, walks through every "Attempt N"
review page, extracts the 5 MCQ/True-False questions (with the option that
is marked as the correct answer), de-duplicates repeated questions across
attempts, and saves everything into a nicely formatted study PDF.

This only ever uses YOUR OWN login credentials and only ever visits pages
that your own account is already authorized to view (your own quiz
submission history).

WHY SELENIUM: The D2L login form's "Log In" button is a plain
<button type="button">, not a submit button - the actual sign-in is
performed entirely by the site's own JavaScript (D2L.LP.Web.Authentication.
Xsrf.Init etc.), which attaches an anti-CSRF token that isn't present
anywhere in the static HTML. A plain requests.post() to the form's action
URL skips that handshake, so the server quietly hands back a fresh
anonymous session even though the response page looks "logged in". Driving
a real browser sidesteps this entirely, since the site's own JS runs
exactly as it does when you log in by hand.

Setup:
    pip install selenium beautifulsoup4 reportlab
    (You need Google Chrome installed. Selenium 4.6+ auto-downloads a
    matching chromedriver for you the first time it runs.)

Usage:
    python uopeople_quiz_scraper.py

You will be prompted for:
    - Username (UoPeople ID)
    - Password
    - Which course, chosen from a numbered menu (edit the COURSES list near
      the top of this file to add/change courses - each entry pairs a
      course label with its org unit code ("ou") and Week 1 quiz code
      ("qi"), so you only ever type numbers/credentials at runtime, never
      the raw codes themselves)

The script always scrapes every week from 1 through 8, even if a week in
the middle comes back with no attempts (e.g. week 4 empty but week 5 still
has data) - it only skips the empty ones rather than stopping early. It
then also scrapes any named quizzes listed in EXTRA_QUIZZES (e.g. "Graded
Quiz Unit 3") by looking each one up on the course's "Quiz List" page and
following its submissions link automatically - no qi code needs to be
hardcoded for these. The output PDF filename reflects only the weeks and
named quizzes that actually had attempts, e.g.
"CS-4403_Week_1_2_3_Graded_Quiz_Unit_3_Quiz_Compilation.pdf".

The PDF is always saved in the same folder as this script file, regardless
of what directory you run the command from.

Tip for finding a new course's codes: open its Week 1 "attempted quizzes"
list page in your browser and look at the URL, e.g.
https://learn.uopeople.edu/d2l/lms/quizzing/user/quiz_submissions.d2l?qi=10185&ou=8455
                                                                          ^^^^^     ^^^^
                                                                    week1_qi    course_code
"""

import re
import os
import sys
import time
import getpass
import html as html_lib
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlparse, parse_qs

from bs4 import BeautifulSoup

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException

from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Flowable,
    KeepTogether
)

BASE_URL = "https://learn.uopeople.edu"
LOGIN_URL = f"{BASE_URL}/d2l/login"

# Add/edit courses here as needed. Each entry maps a menu choice to the
# course's org unit code ("ou") and its Week 1 quiz code ("qi") - see the
# module docstring above for how to find these values for a new course.
COURSES = [
    {"label": "CS-4402 Comparative Programming Languages", "short_code": "CS-4402", "course_code": "8457", "week1_qi": 10141},
    {"label": "CS-4403 Software Engineering", "short_code": "CS-4403", "course_code": "8455", "week1_qi": 10185},
]

# Named (non-weekly) quizzes to also scrape for every course, in addition to
# the weekly "Self-Quiz Unit N" quizzes covered by weeks 1-8 above. Add more
# names here as needed - the script looks each one up by its exact name on
# the course's "quizzes_list.d2l" page and follows its submission link
# automatically, so no qi code needs to be hardcoded for these.
EXTRA_QUIZZES = ["Graded Quiz Unit 3", "Graded Quiz Unit 6", "Review Quiz"]

# The quiz-id (qi) for "Week 1" is DIFFERENT for every course - it is not a
# global constant. Within a single course, qi increments by 1 per week
# (week 2 = week1_qi + 1, week 3 = week1_qi + 2, etc.), but the Week 1
# starting value itself must be supplied by the user (found by opening the
# Week 1 quiz submissions page in the browser and reading the "qi=" value
# out of the URL).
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
    # "eager" returns control once the DOM is interactive, without waiting
    # for every last subresource (webfonts, analytics beacons, etc.) to
    # finish - D2L pages pull in a lot of that and it can otherwise cause
    # driver.get() to hang until the full page-load timeout.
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
    """driver.get() that tolerates a page-load timeout.

    Chrome sometimes never fires "load complete" because of a slow-to-finish
    background resource, even though the page is already fully usable. If
    that happens we just move on and let the caller's own WebDriverWait
    check for the specific element it actually needs.
    """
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
    safe_get(driver, LOGIN_URL)
    wait = WebDriverWait(driver, 20)

    try:
        user_field = wait.until(EC.presence_of_element_located((By.ID, "userName")))
        pass_field = driver.find_element(By.ID, "password")
    except TimeoutException:
        print("Login form did not load in time.")
        return False

    user_field.clear()
    user_field.send_keys(username)
    pass_field.clear()
    pass_field.send_keys(password)

    # The "Log In" button is a plain <button type="button">, so we click it
    # rather than submitting the form directly - this lets the site's own
    # JS run its normal login/XSRF handshake.
    try:
        login_btn = driver.find_element(
            By.XPATH, "//button[normalize-space(text())='Log In']"
        )
    except NoSuchElementException:
        login_btn = driver.find_element(By.ID, "d2l_1_5_318")

    login_btn.click()

    # Wait until we've navigated away from the login page.
    try:
        wait.until(lambda d: "/d2l/login" not in d.current_url)
    except TimeoutException:
        pass

    time.sleep(1.5)  # let any final client-side redirect settle

    if "/d2l/login" in driver.current_url:
        return False

    return True


# --------------------------------------------------------------------------
# Quiz list page -> attempt links
# --------------------------------------------------------------------------

def get_attempt_links(driver: webdriver.Chrome, course_code: str, qi: int) -> List[str]:
    url = (f"{BASE_URL}/d2l/lms/quizzing/user/quiz_submissions.d2l"
           f"?qi={qi}&ou={course_code}")
    safe_get(driver, url)

    wait = WebDriverWait(driver, 20)
    try:
        wait.until(EC.presence_of_element_located((By.PARTIAL_LINK_TEXT, "Attempt")))
    except TimeoutException:
        # Might genuinely have zero attempts, or session dropped - caller
        # will decide based on whether userName field re-appears.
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


def find_quiz_submission_qi(driver: webdriver.Chrome, course_code: str,
                             quiz_name: str) -> Optional[int]:
    """Looks up a quiz by its exact display name on the course's "Quiz List"
    page and returns the "qi" code from its submissions link (the same qi
    that get_attempt_links() expects), or None if the quiz name isn't found
    on the page, or is found but has no submission link yet (no attempts).
    """
    url = f"{BASE_URL}/d2l/lms/quizzing/user/quizzes_list.d2l?ou={course_code}"
    safe_get(driver, url)

    wait = WebDriverWait(driver, 20)
    try:
        wait.until(EC.presence_of_element_located((By.PARTIAL_LINK_TEXT, quiz_name)))
    except TimeoutException:
        pass

    if driver.find_elements(By.ID, "userName"):
        raise RuntimeError("Session appears to be logged out while fetching "
                            "the quiz list page. Login may have expired.")

    soup = BeautifulSoup(driver.page_source, "html.parser")
    target = quiz_name.strip().lower()

    for tr in soup.find_all("tr"):
        if tr.find("th"):
            continue  # a section header row ("Current Quizzes", etc.), not a quiz row

        tds = tr.find_all("td")
        if len(tds) < 2:
            continue

        name_link = tds[0].find("a")
        if not name_link or name_link.get_text(strip=True).lower() != target:
            continue

        # Found the row for this quiz - now look at the "Evaluation Status"
        # column for a link (e.g. "On Attempt") pointing at the submissions
        # page, which carries the qi code we need.
        status_link = tds[1].find("a", href=True)
        if not status_link:
            return None  # quiz exists but has no attempts/submissions yet

        qi_values = parse_qs(urlparse(status_link["href"]).query).get("qi")
        if not qi_values:
            return None

        return int(qi_values[0])

    return None  # quiz name not found on the page at all


def scrape_quiz_attempts(driver: webdriver.Chrome, course_code: str, qi: int,
                          label_prefix: str, all_questions: List[Question],
                          seen_keys: set) -> int:
    """Scrapes every "Attempt N" page for a single already-known qi, appending
    newly-seen questions into all_questions/seen_keys. Returns how many
    attempts were found (0 means none - caller decides what that implies).
    """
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
    """Draws a small empty or filled circle, used as an answer-option marker.

    The circle exactly fills its own bounding box (no internal padding), so
    when it's left-aligned flush against a column boundary, the circle's
    LEFT edge lands precisely on that boundary - not "close to it".
    """

    def __init__(self, filled: bool = False, diameter: float = 2.2 * mm):
        super().__init__()
        self.filled = filled
        self.diameter = diameter
        self.width = diameter
        self.height = diameter

    def draw(self):
        c = self.canv
        r = self.diameter / 2
        c.setLineWidth(1.1)
        c.setStrokeColor(colors.black)
        if self.filled:
            c.setFillColor(colors.black)
            c.circle(r, r, r, stroke=1, fill=1)
        else:
            c.setFillColor(colors.white)
            c.circle(r, r, r, stroke=1, fill=0)


# Width reserved for the question number prefix ("1. ", "33. ", ...). The
# question text starts at this x position. The answer-option circles are
# placed in their own column that ALSO starts at this exact x position, so
# a circle's left edge lands precisely under the first letter of the
# question - not just "near" it.
NUM_COL_WIDTH = 9 * mm
BULLET_COL_WIDTH = 2.2 * mm + 2  # a little breathing room for the stroke
OPTION_TEXT_GAP = 5              # gap (pt) between circle and option text
SPACE_BEFORE_QUESTION = 8       # gap (pt) before each question (a real
                                  # Spacer, since Paragraph.spaceBefore is
                                  # ignored when the paragraph is inside a
                                  # Table cell, as the question text is here)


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
        output_path, pagesize=LETTER,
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

        # 3 columns: an invisible spacer matching the question's indent
        # (so the bullet column starts at the exact same x as the question
        # text), the bullet itself, then the option text with its own gap.
        opt_table = Table(rows, colWidths=[NUM_COL_WIDTH, BULLET_COL_WIDTH, None])
        opt_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 0), (1, -1), "LEFT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("LEFTPADDING", (2, 0), (2, -1), OPTION_TEXT_GAP),
            ("TOPPADDING", (0, 0), (-1, -1), 0.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0.5),
        ]))
        block.append(opt_table)
        story.append(KeepTogether(block))

    doc.build(story)


# --------------------------------------------------------------------------
# Main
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

        for quiz_name in EXTRA_QUIZZES:
            print(f"\n{quiz_name} {short_code}: locating quiz on the quiz list page...")
            try:
                qi = find_quiz_submission_qi(driver, course_code, quiz_name)
            except Exception as e:
                print(f"  Could not read the quiz list page: {e}")
                continue

            if qi is None:
                print(f"  '{quiz_name}' not found, or has no attempts yet - skipping.")
                continue

            print(f"  Fetching list of attempted quizzes...")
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

    week_label_title = ""
    week_label_file = ""
    if weeks_scraped:
        if len(weeks_scraped) == 1:
            week_label_title = f"Week {weeks_scraped[0]}"
            week_label_file = f"Week_{weeks_scraped[0]}"
        else:
            week_nums = "_".join(str(w) for w in weeks_scraped)
            week_label_title = "Week " + ", ".join(str(w) for w in weeks_scraped)
            week_label_file = f"Week_{week_nums}"

    extra_title = ", ".join(extra_quizzes_scraped)
    extra_file = "_".join(name.replace(" ", "_") for name in extra_quizzes_scraped)

    title_middle = " + ".join(part for part in (week_label_title, extra_title) if part)
    file_middle = "_".join(part for part in (week_label_file, extra_file) if part)

    title = f"{course['label']}<br/>{title_middle} Quiz Compilation"
    filename = f"{short_code}_{file_middle}_Compilation.pdf"
    script_dir = os.path.dirname(os.path.abspath(__file__))
    output_path = os.path.join(script_dir, filename)

    print(f"\nCollected {len(all_questions)} unique questions. Building PDF...")
    build_pdf(all_questions, output_path, title)
    print(f"PDF Saved: {output_path}\n")


if __name__ == "__main__":
    main()