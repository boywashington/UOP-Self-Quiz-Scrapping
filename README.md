# UoPeople Attempted Quiz Scraper

A Python/Selenium tool for signed-in University of the People Brightspace
accounts. It collects questions from your own attempted quizzes, removes
duplicate questions, and writes a formatted A4 study PDF.

The script currently has two courses configured:

| Course label                              | Course code   | Week 1 QI |
|-------------------------------------------|---------------|-----------|
| BUS-2204 Personal Finance                 | `22164`       | `13689`   |
| CS-4407 Data Mining & Machine Learning    | `22431`       | `14246`   |

> **Scope of access:** Use this script only with your own account and only
> for quiz submissions you are authorized to review. It does not bypass
> Brightspace access controls or fetch content that your account cannot
> already view.

## What the script does

- Opens a visible Chrome browser and signs in to `learn.uopeople.edu`
- Uses flexible username/password field selectors
- Allows manual completion of login if the portal cannot be detected
- Presents the configured courses in a numbered menu
- Scrapes attempted quizzes for weeks 1 through 8
- Dynamically finds recorded **Graded Quiz** and **Review Quiz** entries
- Extracts question text and answer options from attempt-review pages
- Detects answers marked by Brightspace as `Correct Response` or
  `Correct Answer`
- De-duplicates questions that repeat across attempts or quizzes
- Writes an A4 PDF beside `uopeople_quiz_scraper.py`

## Supported question format

The parser collects questions that have a visible option table containing
one or more options. For each option, it checks Brightspace's correct-answer
indicator before adding the question to the PDF.

The PDF shows:

- A numbered question
- One answer option per row
- A filled black circle and bold green text for a detected correct answer
- An empty circle for the other options

```text
1. Which model executes code line-by-line?

   ○  Static
   ●  Interpreted
   ○  Compiled
   ○  Hybrid
```

The question text and each option are processed as HTML fragments and
normalized to plain text. Brightspace layouts or question types that do not
match this parser's expected anchors and option table may be skipped.

## Requirements

- Python 3.9 or newer
- Google Chrome
- A UoPeople student account
- A quiz attempt history available to that account
- Internet access to `learn.uopeople.edu`

Python packages:

```text
selenium>=4.6
beautifulsoup4
reportlab
```

Selenium Manager can provide the matching ChromeDriver for supported Selenium
versions, so a separate ChromeDriver download is normally unnecessary.

## Installation

```bash
git clone https://github.com/boywashington/UOP-Self-Quiz-Scrapping.git
cd UOP-Self-Quiz-Scrapping
python -m pip install -r requirements.txt
```

## Usage

Run the script from a terminal:

```bash
python uopeople_quiz_scraper.py
```

You will be prompted for:

| Prompt    | Description                                           |
|-----------|-------------------------------------------------------|
| Username  | UoPeople student ID                                   |
| Password  | Portal password; entered securely through `getpass`   |
| Course    | Configured course selected by number                  |

Chrome opens in a visible browser window. The script closes it after its
scraping pass.

### Scraping sequence

1. **Login:** The script tries common Brightspace username and password
   selectors. If the form is not detected, it leaves Chrome open and asks you
   to finish login manually, including SSO or MFA if applicable.
2. **Weekly quizzes:** It tries `Week 1` through `Week 8` using:
   `qi = week1_qi + (week - 1)`.
   Weeks without attempt links are skipped and do not stop later weeks from
   being scanned.
3. **Graded and review quizzes:** It opens the course quiz list and discovers
   quizzes whose names contain `Graded Quiz` or `Review Quiz`. Their submission
   QI values are extracted dynamically from the quiz or status links.
4. **Attempt pages:** For each discovered attempt, the script parses the
   Brightspace attempt HTML and de-duplicates questions by normalized question
   text and normalized option text.
5. **PDF:** If at least one question is found, the script builds the PDF and
   saves it in the directory containing the Python script.

If no questions are collected, the script prints `No questions were collected`
and exits without creating a PDF.

## Output names and titles

The filename combines the course short code, scraped week ranges, and
abbreviated Graded/Review quiz names.

Examples:

```text
BUS-2204_Week_1-6_GQ-3.pdf
CS-4407_Week_1-6_GQ-3_GQ-6.pdf
```

The script abbreviates quiz names as follows:

| Discovered name       | Filename/title abbreviation   |
|-----------------------|-------------------------------|
| Graded Quiz Unit 3    | `GQ-3`                        |
| Graded Quiz 6         | `GQ-6`                        |
| Review Quiz           | `RQ`                          |
| Self Quiz Unit 2      | `SQ-2` (naming helper only; the scraper does not discover self quizzes) |

The PDF title uses the full course label on the first line. The second line
lists scraped week ranges and discovered quiz abbreviations, for example:

```text
CS-4407  Data Mining & Machine Learning
Week 1, 2, 3, 4, 5, 6 + GQ-3 + GQ-6
```

## Adding or changing a course

Edit `COURSES` near the top of `uopeople_quiz_scraper.py`:

```python
COURSES = [
    {
        "label": "BUS-2204 Personal Finance",
        "short_code": "BUS-2204",
        "course_code": "22164",
        "week1_qi": 13689,
    },
]
```

Each entry contains:

- `label`: Full course name shown in the menu and PDF title
- `short_code`: Course code used in the PDF filename
- `course_code`: The `ou` value for the course
- `week1_qi`: The `qi` value for the course's Week 1 attempted-quizzes page

To find the values, open a Week 1 attempted-quizzes page in Brightspace and
inspect its URL:

```text
.../quiz_submissions.d2l?qi=13689&ou=22164
                            ^^^^^   ^^^^^
                         week1_qi  course_code
```

Weeks 2-8 are calculated by incrementing `week1_qi` by one per week, matching
the current page-navigation assumption in the script.

## How it works

1. **Login** - Selenium drives the actual login form or pauses for manual login
   and MFA/SSO.
2. **Weekly attempt lists** - `get_attempt_links()` finds links whose text is
   `Attempt N` on each weekly submission page.
3. **Dynamic quiz discovery** - `find_extra_quizzes()` scans the course quiz
   list for graded and review quizzes and extracts their submission QI values.
4. **Attempt parsing** - `parse_attempt_html()` finds question anchors,
   adjacent option tables, option text, and correct-answer indicators.
5. **De-duplication** - `dedup_key()` normalizes and compares question text plus
   the set of option text, preserving only the first occurrence.
6. **PDF generation** - ReportLab creates the A4 document with numbered
   questions, filled black/empty answer circles, and green bold correct answers.

## Troubleshooting

- **Chrome cannot start:** Confirm Chrome is installed and Selenium can launch
  it. The script reports the Selenium startup error directly.
- **Login was not detected:** Complete the login manually in Chrome, then press
  Enter in the terminal. If the login form is detected but credentials fail,
  verify the UoPeople ID and password.
- **An additional login step appears:** Complete SSO, MFA, or verification in
  Chrome and press Enter after the browser leaves the login page.
- **Session appears to be logged out:** Login may have expired or Brightspace
  may have redirected to its login page. Restart the script and sign in again.
- **No attempts found for every week:** Confirm `course_code` and `week1_qi`
  in `COURSES`. Both values are course-specific.
- **Expected graded/review quiz is missing:** The discovery parser expects the
  quiz name to contain `Graded Quiz` or `Review Quiz`, and the matching row
  needs a submission link containing a `qi` value.
- **A question is omitted:** The parser currently targets Brightspace question
  anchors and adjacent `d_t` option tables. Unsupported page layouts or question
  types may be skipped rather than parsed incorrectly.
- **Page load timeout:** The script uses eager page loading and a
  `PAGE_LOAD_TIMEOUT` of 40 seconds. If a slow page still times out, the script
  stops the remaining page load and continues.

## Responsible use

Automating access may be restricted by your institution's acceptable-use policy
even when the data belongs to your own account. Check UoPeople's policies and
use the script only for personal study review of quiz submissions you are
authorized to access.