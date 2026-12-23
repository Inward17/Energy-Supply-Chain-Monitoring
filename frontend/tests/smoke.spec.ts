import { expect, test, type Page } from "@playwright/test"

const PAGES = [
  ["overview", "Overview"],
  ["map", "Threat Map"],
  ["risk", "Risk Intelligence"],
  ["market", "Market Pulse"],
  ["reroute", "Reroute Matrix"],
  ["spr", "SPR Optimizer"],
  ["war", "Executive War Room"],
  ["history", "Historical Validation"],
] as const

/** Fail the test on any uncaught exception — a render crash is the most
 *  important regression this suite exists to catch. */
function trackErrors(page: Page) {
  const errors: string[] = []
  page.on("pageerror", (e) => errors.push(e.message))
  return errors
}

const isMobile = (name: string) => name === "mobile"

test("app shell loads and reports the backend as offline", async ({ page }) => {
  const errors = trackErrors(page)
  await page.goto("/dashboard/")
  await expect(page).toHaveTitle(/MERIDIAN/)
  // The build points at a closed port, so the honest state is "offline".
  await expect(page.getByRole("button", { name: /backend offline/i }).first()).toBeVisible()
  expect(errors).toEqual([])
})

test("every page renders without crashing", async ({ page }, info) => {
  test.skip(isMobile(info.project.name), "desktop covers routing; mobile has its own checks")
  const errors = trackErrors(page)
  await page.goto("/dashboard/")
  for (const [hash, title] of PAGES) {
    await page.goto(`/dashboard/#${hash}`)
    await expect(page.locator("header h1:visible")).toHaveText(title)
  }
  expect(errors).toEqual([])
})

test("a degraded reply sent as a 200 shows as offline, not a crash", async ({ page }) => {
  const errors = trackErrors(page)
  await page.route("**/api/**", (r) =>
    r.fulfill({
      json: { status: "degraded", error: "Data temporarily unavailable" },
      headers: { "access-control-allow-origin": "*", "access-control-allow-headers": "*" },
    }),
  )
  await page.goto("/dashboard/")
  await expect(page.getByRole("button", { name: /backend offline/i }).first()).toBeVisible()
  expect(errors).toEqual([])
})

test("desktop shows the sidebar, not the tab bar", async ({ page }, info) => {
  test.skip(isMobile(info.project.name))
  await page.goto("/dashboard/")
  await expect(page.getByRole("navigation", { name: "Primary" })).toBeVisible()
  await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden()
  await page.getByRole("navigation", { name: "Primary" }).getByRole("link", { name: "SPR Optimizer" }).click()
  await expect(page).toHaveURL(/#spr$/)
})

test("phone shows a five-tab bar and never scrolls sideways", async ({ page }, info) => {
  test.skip(!isMobile(info.project.name))
  const errors = trackErrors(page)
  await page.goto("/dashboard/")
  const tabs = page.getByRole("navigation", { name: "Main" }).getByRole("link")
  await expect(tabs).toHaveText(["Overview", "Map", "Risk", "Markets", "Respond"])
  await expect(page.getByRole("navigation", { name: "Primary" })).toBeHidden()

  for (const [hash] of PAGES) {
    await page.goto(`/dashboard/#${hash}`)
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow, `#${hash} overflows horizontally`).toBeLessThanOrEqual(0)
  }

  // Grouped tabs expose their sub-pages.
  await page.goto("/dashboard/#war")
  await expect(page.getByRole("navigation", { name: "Respond tools" }).getByRole("link")).toHaveText(["War Room", "Reroute", "SPR"])
  expect(errors).toEqual([])
})

test("theme toggle switches to light and survives a reload", async ({ page }, info) => {
  await page.emulateMedia({ colorScheme: "dark" })
  await page.goto("/dashboard/")
  const html = page.locator("html")
  await expect(html).toHaveClass(/\bdark\b/)

  if (isMobile(info.project.name)) {
    await page.getByRole("button", { name: "Filters" }).click()
    await page.getByRole("checkbox", { name: "Light theme" }).check()
  } else {
    await page.getByRole("button", { name: "Switch to light theme" }).click()
  }
  await expect(html).toHaveClass(/\blight\b/)
  await page.reload()
  await expect(html).toHaveClass(/\blight\b/)
})

test("landing page leads to the dashboard and stays readable offline", async ({ page }) => {
  const errors = trackErrors(page)
  await page.goto("/")
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible()
  await expect(page.getByText(/live score is not available/i)).toBeVisible()
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(0)
  await page.getByRole("main").getByRole("link", { name: "Open dashboard" }).first().click()
  await expect(page).toHaveURL(/\/dashboard\/$/)
  await expect(page.locator("header h1:visible")).toHaveText("Overview")
  expect(errors).toEqual([])
})

test("links from before the landing page still open their dashboard page", async ({ page }) => {
  await page.goto("/#spr")
  await expect(page).toHaveURL(/\/dashboard\/#spr$/)
  await expect(page.locator("header h1:visible")).toHaveText("SPR Optimizer")
  // Same link opened in a tab already on the landing page: only the hash changes.
  await page.goto("/")
  await page.evaluate(() => { location.hash = "map" })
  await expect(page).toHaveURL(/\/dashboard\/#map$/)
})

test("keyboard users can skip the navigation", async ({ page }) => {
  await page.goto("/dashboard/#risk")
  await page.keyboard.press("Tab")
  await page.keyboard.press("Enter")
  await expect(page.locator("#main")).toBeFocused()
  await expect(page).toHaveURL(/#risk$/)
})
