import { expect, Locator, Page, test as base } from "@playwright/test";

export { expect };

/**
 * Every test also fails if the page tries to reach anything but this machine (the request is blocked)
 * or throws an uncaught error.
 */
export const test = base.extend<{ guard: void }>({
  guard: [
    async ({ context }, use) => {
      const external: string[] = [];
      const pageErrors: string[] = [];
      await context.route(
        (url) => url.protocol.startsWith("http") && url.hostname !== "127.0.0.1",
        (route) => {
          external.push(route.request().url());
          return route.abort();
        },
      );
      context.on("weberror", (error) => pageErrors.push(error.error().message));
      await use();
      expect(external, "requests to outside hosts").toEqual([]);
      expect(pageErrors, "uncaught page errors").toEqual([]);
    },
    { auto: true },
  ],
});

export async function openDashboard(page: Page) {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Filter by All Ingested Records" })).toBeVisible();
}

/** Ledger rows containing `text` (a UTR or part of the narration). */
export function ledgerRow(page: Page, text: string): Locator {
  return page.getByRole("table", { name: "Reconciliation ledger" }).locator('tr[id^="record-"]').filter({ hasText: text });
}

/** A status tab above the ledger, checked together with its count. */
export function statusTab(page: Page, label: string, count: number): Locator {
  return page.getByRole("button", { name: new RegExp(`^${label}\\s*${count}\\s*\\[\\d\\]$`) });
}

/** Clicks and waits for the API call the click makes, failing if the backend refuses it. */
export async function clickAndWaitForApi(page: Page, button: Locator, path: RegExp) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => path.test(r.url()) && r.request().method() === "POST"),
    button.click(),
  ]);
  expect(response.ok(), `${response.status()} from ${response.url()}`).toBeTruthy();
  return response;
}
