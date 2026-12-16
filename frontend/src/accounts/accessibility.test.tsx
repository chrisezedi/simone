import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it, vi } from "vitest"

import { accountsHandler } from "@/mocks/handlers"
import {
  connectedAccountsBody,
  notConnectedYouTube,
  otherChannelWaitingYouTube,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { ConnectedAccountsPage } from "./ConnectedAccountsPage"

afterEach(() => {
  window.history.replaceState(null, "", "/")
})

function renderPage() {
  return renderWithQuery(
    <ConnectedAccountsPage onNavigate={vi.fn()} sendTabTo={vi.fn()} />
  )
}

describe("screen readers", () => {
  it("find one page heading, a heading for each platform, real buttons and a real link back", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    renderPage()
    await screen.findByRole("heading", { name: "YouTube" })
    expect(
      screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)
    ).toEqual(["Connected accounts"])
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)
    ).toEqual(["YouTube", "Instagram", "TikTok", "Facebook"])
    expect(screen.getByRole("link", { name: "Back to the board" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "Connect" }).tagName).toBe(
      "BUTTON"
    )
  })

  it("hear the login result in a status region that is there before it fills", async () => {
    window.history.replaceState(
      null,
      "",
      "/?page=connected-accounts&login=cancelled"
    )
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    renderPage()
    // The region exists from the first paint (before the accounts load), so its text is announced.
    expect(screen.getByRole("status")).toBeTruthy()
    expect((await screen.findByRole("status")).textContent).toBe(
      "Login cancelled"
    )
  })

  it("hear a failed action as an alert tied to the row's buttons", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(otherChannelWaitingYouTube()))
        .handler,
      http.post("*/connected-accounts/youtube/switch", () =>
        HttpResponse.json(
          { error: "No other channel is waiting." },
          { status: 409 }
        )
      )
    )
    renderPage()
    const heading = await screen.findByRole("heading", { name: "YouTube" })
    const row = within(heading.closest("li") ?? document.body)
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    const alert = await row.findByRole("alert")
    expect(alert.textContent).toBe("No other channel is waiting.")
    expect(
      row
        .getByRole("button", { name: "Log in again" })
        .getAttribute("aria-describedby")
    ).toBe(alert.id)
  })

  it("only spin the working icon for viewers who allow motion", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler,
      http.post(
        "*/connected-accounts/youtube/login",
        () => new Promise<never>(() => {})
      )
    )
    renderPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "Connect" }))
    const spinner = await screen.findByTestId("account-spinner")
    expect(spinner.getAttribute("class")).toMatch(
      /(^| )motion-safe:animate-spin( |$)/
    )
  })
})
