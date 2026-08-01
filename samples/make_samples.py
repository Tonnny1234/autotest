#!/usr/bin/env python3
"""Creates the two sample spreadsheets used in the README walkthrough."""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).parent
HEADER_FILL = PatternFill("solid", fgColor="1F2A44")
HEADER_FONT = Font(color="FFFFFF", bold=True)


def _style(ws, widths):
    for cell in ws[1]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"


def data_sets() -> Path:
    """No Steps column -> every row is a data set applied to the parsed requirements."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Login Data"
    ws.append(["Case", "Username", "Password", "Expected Message"])
    ws.append(["valid user", "standard_user", "secret_sauce", "Products"])
    ws.append(["locked out", "locked_out_user", "secret_sauce", "Sorry, this user has been locked out"])
    ws.append(["bad password", "standard_user", "wrong_password", "Username and password do not match"])
    ws.append(["empty password", "standard_user", "", "Password is required"])
    _style(ws, {"A": 18, "B": 20, "C": 18, "D": 46})
    out = HERE / "test_data.xlsx"
    wb.save(out)
    return out


def full_cases() -> Path:
    """Has a Steps column -> each row is a complete test case on its own."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Test Cases"
    ws.append(["Test ID", "Title", "Priority", "Steps", "Expected Result"])
    rows = [
        (
            "TC-101", "Login with valid credentials", "critical",
            "Go to /\n"
            "Enter {{username}} in the Username field\n"
            "Enter {{password}} in the Password field\n"
            "Click Login\n"
            "The url should contain inventory",
            "Products",
        ),
        (
            "TC-102", "Login rejects a wrong password", "high",
            "Go to /\n"
            "Enter {{username}} in the Username field\n"
            "Enter wrong_password in the Password field\n"
            "Click Login",
            "Username and password do not match",
        ),
        (
            "TC-103", "Add an item to the cart", "high",
            "Go to /\n"
            "Enter {{username}} in the Username field\n"
            "Enter {{password}} in the Password field\n"
            "Click Login\n"
            "Click 'Add to cart'\n"
            "Click 'shopping_cart_link'",
            "Sauce Labs Backpack",
        ),
    ]
    for r in rows:
        ws.append(list(r))
    for row in ws.iter_rows(min_row=2):
        row[3].alignment = Alignment(wrap_text=True, vertical="top")
    _style(ws, {"A": 12, "B": 38, "C": 12, "D": 58, "E": 40})
    out = HERE / "test_cases.xlsx"
    wb.save(out)
    return out


if __name__ == "__main__":
    print("wrote", data_sets())
    print("wrote", full_cases())
