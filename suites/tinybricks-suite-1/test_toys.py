"""Toys

Recorded from https://tinybricks.in/
Standalone pytest + Playwright test. It uses the standard `page` fixture of pytest-playwright,
so it runs in any Playwright (Python) project:
    pip install pytest-playwright && playwright install
    pytest test_toys.py --headed
"""
import os
import re

from playwright.sync_api import Page, expect


def test_toys(page: Page) -> None:
    # Step 1: Open https://tinybricks.in/
    page.goto('https://tinybricks.in/')
    # Check: Check the page address is "https://tinybricks.in/"
    expect(page).to_have_url(re.compile("^" + re.escape('https://tinybricks.in/')))
    # Check: Check the page title is "TinyBricks – Mini Brick Collectibles for Every Fan – Tiny Bricks"
    expect(page).to_have_title(re.compile(re.escape('TinyBricks – Mini Brick Collectibles for Every Fan – Tiny Bricks')))
    # Step 2: Click on "Anime Collection" link
    page.get_by_role("link", name="Anime Collection").click()
    # Step 3: Click on "Naruto Uzumaki Mini Building" link
    page.get_by_role("link", name="Naruto Uzumaki Mini Building").click()
    # Step 4: Click on text "BUILD"
    page.get_by_text("BUILD", exact=True).click()
    # Step 5: Click on "Buy it now" button
    page.get_by_role("button", name="Buy it now").click()
    # Step 6: Click on "Enter coupon code" textbox in element iframe[title="Checkout window"]
    page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("textbox", name="Enter coupon code").click()
    # Step 7: Enter "123456789" in "Enter coupon code" textbox in element iframe[title="Checkout window"]
    page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("textbox", name="Enter coupon code").fill('123456789')
    # Check: Check the field holds "123456789"
    expect(page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("textbox", name="Enter coupon code")).to_have_value('123456789')
    # Step 8: Click on "Apply" button in element iframe[title="Checkout window"]
    page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("button", name="Apply").click()
    # Step 9: Click on "Enter Mobile Number" textbox in element iframe[title="Checkout window"]
    page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("textbox", name="Enter Mobile Number").click()
    # Step 10: Enter "98765 432" in "Enter Mobile Number" textbox in element iframe[title="Checkout window"]
    page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("textbox", name="Enter Mobile Number").fill('98765 432')
    # Check: Check the field holds "98765 432"
    expect(page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("textbox", name="Enter Mobile Number")).to_have_value('98765 432')
    # Step 11: Click on "Close" button in element iframe[title="Checkout window"]
    page.locator("iframe[title=\"Checkout window\"]").content_frame.get_by_role("button", name="Close").click()
