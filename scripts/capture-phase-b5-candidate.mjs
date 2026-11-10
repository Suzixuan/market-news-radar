import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const playwrightPath = process.env.MNR_PLAYWRIGHT_PATH;
if (!playwrightPath) {
  throw new Error("Set MNR_PLAYWRIGHT_PATH to the installed Playwright package directory");
}
const { chromium } = require(playwrightPath);

const outputDir = path.resolve(process.argv[2] || ".run/phase-b5-visual");
fs.mkdirSync(outputDir, { recursive: true });
const browser = await chromium.launch({
  executablePath:
    process.env.MNR_EDGE_PATH || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  headless: true,
  args: ["--no-proxy-server"],
});

async function metrics(page, name) {
  const data = await page.evaluate(() => ({
    url: location.href,
    viewport: `${innerWidth}x${innerHeight}`,
    bodyText: document.body.innerText,
    docScrollWidth: document.documentElement.scrollWidth,
    overflowX: document.documentElement.scrollWidth > innerWidth,
    elementOverflowX: Array.from(document.querySelectorAll("body *")).some(
      (element) => element.scrollWidth > element.clientWidth + 1,
    ),
    newsRows: document.querySelectorAll(".ws-news-row").length,
  }));
  fs.writeFileSync(path.join(outputDir, `${name}.json`), JSON.stringify(data, null, 2));
}

async function openTicker(page, tabName) {
  await page.goto("http://127.0.0.1:3012/news", { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  const nvda = page.locator(".ws-wl-row").first();
  if ((await nvda.count()) === 0) {
    fs.writeFileSync(path.join(outputDir, "capture-debug.txt"), await page.locator("body").innerText());
    fs.writeFileSync(
      path.join(outputDir, "capture-console.json"),
      JSON.stringify(await page.evaluate(() => performance.getEntriesByType("resource").map((entry) => entry.name)), null, 2),
    );
    throw new Error("NVDA row was not rendered; diagnostic evidence saved");
  }
  await nvda.click();
  await page.getByRole("heading", { name: "NVDA 新闻" }).waitFor();
  if (tabName !== "重点") await page.getByRole("tab", { name: tabName, exact: true }).click();
  await page.getByText(/24h：重点/).waitFor();
  await page.waitForTimeout(1500);
}

const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
await openTicker(desktop, "重点");
await desktop.screenshot({ path: path.join(outputDir, "nvda-focus-1440x900.png") });
await metrics(desktop, "nvda-focus-1440x900");
await desktop.getByRole("tab", { name: "关联", exact: true }).click();
await desktop.waitForTimeout(1000);
await desktop.screenshot({ path: path.join(outputDir, "nvda-related-1440x900.png") });
await metrics(desktop, "nvda-related-1440x900");

await desktop.goto("http://127.0.0.1:3012/events", { waitUntil: "networkidle" });
await desktop.waitForTimeout(1000);
await desktop.screenshot({ path: path.join(outputDir, "catalyst-core-1440x900.png") });
await metrics(desktop, "catalyst-core-1440x900");

const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } });
await openTicker(mobile, "重点");
await mobile.screenshot({ path: path.join(outputDir, "nvda-focus-390x844.png"), fullPage: false });
await metrics(mobile, "nvda-focus-390x844");

await browser.close();
