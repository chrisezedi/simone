import { QueryClientProvider, focusManager } from "@tanstack/react-query"
import { act, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { delay, http, HttpResponse } from "msw"
import { StrictMode } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { InstagramAccountOut } from "@/api/generated"
import { makeQueryClient } from "@/api/queryClient"
import { accountsDownHandler, accountsHandler } from "@/mocks/handlers"
import {
  ACCOUNT_API_ERRORS,
  connectedAccountsBody,
  instagramAccount,
  connectedYouTube,
  keysMissingYouTube,
  loginRanOutYouTube,
  notConnectedYouTube,
  otherChannelWaitingYouTube,
  reconnectSoonYouTube,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { ConnectedAccountsPage } from "./ConnectedAccountsPage"

const LOGIN_ADDRESS = "https://accounts.google.test/login?state=abc"

afterEach(() => {
  window.history.replaceState(null, "", "/")
  focusManager.setFocused(undefined)
})

function renderPage(sendTabTo: (address: string) => void = vi.fn()) {
  return renderWithQuery(
    <ConnectedAccountsPage onNavigate={vi.fn()} sendTabTo={sendTabTo} />
  )
}

/** The YouTube row once it has loaded. */
async function youTubeRow() {
  const heading = await screen.findByRole("heading", { name: "YouTube" })
  const row = heading.closest("li")
  if (row === null) throw new Error("the YouTube heading is not in a row")
  return within(row)
}

function serveLogin(requests: unknown[] = []) {
  server.use(
    http.post("*/connected-accounts/youtube/login", async ({ request }) => {
      requests.push(await request.json())
      return HttpResponse.json({ login_url: LOGIN_ADDRESS })
    })
  )
  return requests
}

describe("loading", () => {
  it("says it is loading, then shows the accounts", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    renderPage()
    expect(screen.getByText("Loading connected accounts…")).toBeTruthy()
    expect(
      await screen.findByRole("heading", { name: "Connected accounts" })
    ).toBeTruthy()
    expect((await youTubeRow()).getByText("Not connected")).toBeTruthy()
  })

  it("says Simone can't be reached, with a way to try again", async () => {
    server.use(accountsDownHandler())
    renderPage()
    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("Couldn't reach Simone")

    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Try again" }))
    expect((await youTubeRow()).getByText("Not connected")).toBeTruthy()
    expect(screen.queryByRole("alert")).toBeNull()
  })
})

describe("one row per platform", () => {
  it("lists TikTok and Facebook as coming later, with no buttons", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    renderPage()
    await youTubeRow()
    for (const name of ["TikTok", "Facebook"]) {
      const heading = screen.getByRole("heading", { name })
      const row = within(heading.closest("li") ?? document.body)
      expect(row.getByText("Coming later")).toBeTruthy()
      expect(row.queryByRole("button")).toBeNull()
    }
  })
})

describe("the Instagram row", () => {
  it.each([
    ["connected", "Connected as @example_account"],
    [
      "token_missing",
      "Not connected. Add INSTAGRAM_ACCESS_TOKEN to .env, then restart Simone.",
    ],
    [
      "token_refused",
      "Instagram refused the access token. Put a new INSTAGRAM_ACCESS_TOKEN in .env, then restart Simone.",
    ],
    [
      "no_account",
      "The access token doesn't give Simone any Instagram account. Put a token made for your account in INSTAGRAM_ACCESS_TOKEN in .env, then restart Simone.",
    ],
    [
      "test_database_needs_pretend",
      "This server uses the test database (simone_test), so it won't talk to the real Instagram. Set SIMONE_PRETEND_INSTAGRAM_URL to the pretend Instagram.",
    ],
    [
      "unreachable",
      "Couldn't reach Instagram, so Simone can't tell whether it is connected. Check your internet, then open this page again.",
    ],
  ] satisfies [InstagramAccountOut["state"], string][])(
    "%s: says what it means and what to do, with no button",
    async (state, sentence) => {
      server.use(
        accountsHandler(
          connectedAccountsBody(notConnectedYouTube(), instagramAccount(state))
        ).handler
      )
      renderPage()
      await youTubeRow()
      const heading = screen.getByRole("heading", { name: "Instagram" })
      const row = within(heading.closest("li") ?? document.body)
      expect(row.getByText(sentence)).toBeTruthy()
      expect(row.queryByText("Coming later")).toBeNull()
      expect(row.queryByRole("button")).toBeNull()
    }
  )
})

describe("the YouTube row", () => {
  it("not connected: offers Connect only", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(row.getByText("Not connected")).toBeTruthy()
    expect(row.getByRole("button", { name: "Connect" })).toBeTruthy()
    expect(row.queryByRole("button", { name: "Disconnect" })).toBeNull()
  })

  it("connected: shows the title and the handle exactly as given, with Disconnect", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(connectedYouTube())).handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(
      row.getByText("Connected as subspace (@example_channel)")
    ).toBeTruthy()
    expect(row.getByRole("button", { name: "Disconnect" })).toBeTruthy()
    expect(row.queryByRole("button", { name: "Connect" })).toBeNull()
    expect(row.queryByRole("button", { name: "Reconnect" })).toBeNull()
    expect(row.queryByText(/Reconnect by/)).toBeNull()
  })

  it("connected without a handle: shows only the title", async () => {
    server.use(
      accountsHandler(
        connectedAccountsBody(connectedYouTube({ channel_handle: null }))
      ).handler
    )
    renderPage()
    expect((await youTubeRow()).getByText("Connected as subspace")).toBeTruthy()
  })

  it("login ending soon: says by which day, in the viewer's own time, with Reconnect", async () => {
    // Built from local time, so the day is the same in any time zone.
    const endsAt = new Date(2026, 11, 17, 12).toISOString()
    server.use(
      accountsHandler(connectedAccountsBody(reconnectSoonYouTube(endsAt)))
        .handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(
      row.getByText("Connected as subspace (@example_channel)")
    ).toBeTruthy()
    expect(row.getByText("Reconnect by Thu 17 Dec")).toBeTruthy()
    expect(row.getByRole("button", { name: "Reconnect" })).toBeTruthy()
    expect(row.getByRole("button", { name: "Disconnect" })).toBeTruthy()
  })

  it("login ran out: names the channel, with Reconnect and Disconnect", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(loginRanOutYouTube())).handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(
      row.getByText("Login ran out for subspace (@example_channel)")
    ).toBeTruthy()
    expect(row.getByRole("button", { name: "Reconnect" })).toBeTruthy()
    expect(row.getByRole("button", { name: "Disconnect" })).toBeTruthy()
  })

  it("keys missing: names the settings, says to restart, and has no buttons", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(keysMissingYouTube())).handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(
      row.getByText(
        "Add YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET to .env, then restart Simone."
      )
    ).toBeTruthy()
    expect(row.queryByRole("button")).toBeNull()
  })

  it("keys missing: names only the one that is missing", async () => {
    server.use(
      accountsHandler(
        connectedAccountsBody(keysMissingYouTube(["YOUTUBE_CLIENT_SECRET"]))
      ).handler
    )
    renderPage()
    expect(
      (await youTubeRow()).getByText(
        "Add YOUTUBE_CLIENT_SECRET to .env, then restart Simone."
      )
    ).toBeTruthy()
  })
})

describe("a different channel waiting", () => {
  it("says which channel was logged in and which one Simone posts to, with both choices", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(otherChannelWaitingYouTube()))
        .handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(
      row.getByText(
        "You logged in to @second_channel, but Simone posts to @example_channel"
      )
    ).toBeTruthy()
    expect(row.getByRole("button", { name: "Log in again" })).toBeTruthy()
    expect(
      row.getByRole("button", { name: "Switch to this channel" })
    ).toBeTruthy()
  })

  it("uses the titles where a handle is missing", async () => {
    server.use(
      accountsHandler(
        connectedAccountsBody({
          ...otherChannelWaitingYouTube({
            title: "Second channel",
            handle: null,
          }),
          channel_handle: null,
        })
      ).handler
    )
    renderPage()
    expect(
      (await youTubeRow()).getByText(
        "You logged in to Second channel, but Simone posts to subspace"
      )
    ).toBeTruthy()
  })

  it("sits beside a login that ran out", async () => {
    server.use(
      accountsHandler(
        connectedAccountsBody({
          ...otherChannelWaitingYouTube(),
          state: "login_ran_out",
        })
      ).handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(row.getByText(/Login ran out for subspace/)).toBeTruthy()
    expect(row.getByText(/You logged in to @second_channel/)).toBeTruthy()
    // Reconnect would do the same as "Log in again", so only one of them shows.
    expect(row.getByRole("button", { name: "Log in again" })).toBeTruthy()
    expect(row.queryByRole("button", { name: "Reconnect" })).toBeNull()
  })

  it("Switch changes the channel and the row refreshes", async () => {
    let switched = false
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          switched
            ? connectedYouTube({
                channel_title: "Second channel",
                channel_handle: "@second_channel",
              })
            : otherChannelWaitingYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/switch", () => {
        switched = true
        return new HttpResponse(null, { status: 204 })
      })
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    expect(
      await row.findByText("Connected as Second channel (@second_channel)")
    ).toBeTruthy()
    expect(row.queryByText(/You logged in to/)).toBeNull()
  })

  it("Switch refused: shows the API's words and refreshes, so the old notice goes", async () => {
    let waiting = true
    const { handler, requests } = accountsHandler(() =>
      connectedAccountsBody(
        waiting ? otherChannelWaitingYouTube() : connectedYouTube()
      )
    )
    server.use(
      handler,
      http.post("*/connected-accounts/youtube/switch", () => {
        waiting = false
        return HttpResponse.json(
          { error: ACCOUNT_API_ERRORS.NO_CHANNEL_WAITING },
          { status: 409 }
        )
      })
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    expect((await row.findByRole("alert")).textContent).toBe(
      ACCOUNT_API_ERRORS.NO_CHANNEL_WAITING
    )
    await waitFor(() => expect(row.queryByText(/You logged in to/)).toBeNull())
    expect(requests.length).toBe(2)
  })
})

describe("logging in", () => {
  it.each([
    ["Connect", () => notConnectedYouTube()],
    ["Reconnect", () => loginRanOutYouTube()],
    ["Log in again", () => otherChannelWaitingYouTube()],
  ])(
    "%s asks for the login address with this board's address, then sends this tab there",
    async (label, youtube) => {
      server.use(accountsHandler(connectedAccountsBody(youtube())).handler)
      const requests = serveLogin()
      const sendTabTo = vi.fn()
      renderPage(sendTabTo)
      const row = await youTubeRow()
      await userEvent.setup().click(row.getByRole("button", { name: label }))
      await waitFor(() => expect(sendTabTo).toHaveBeenCalledWith(LOGIN_ADDRESS))
      expect(sendTabTo).toHaveBeenCalledTimes(1)
      expect(requests).toEqual([{ board_address: window.location.origin }])
    }
  )

  it("refuses an address that is not a web address, and says so", async () => {
    for (const unsafe of [
      "javascript:alert(1)",
      "data:text/html,hi",
      "//evil.test/login",
    ]) {
      server.use(
        accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler,
        http.post("*/connected-accounts/youtube/login", () =>
          HttpResponse.json({ login_url: unsafe })
        )
      )
      const sendTabTo = vi.fn()
      const { unmount } = renderPage(sendTabTo)
      const row = await youTubeRow()
      await userEvent
        .setup()
        .click(row.getByRole("button", { name: "Connect" }))
      expect((await row.findByRole("alert")).textContent).toContain(
        "isn't a web address"
      )
      expect(sendTabTo).not.toHaveBeenCalled()
      // The button works again.
      expect(
        row.getByRole("button", { name: "Connect" }).hasAttribute("disabled")
      ).toBe(false)
      unmount()
    }
  })

  it("can't be pressed twice: one request, and every button waits meanwhile", async () => {
    const endsAt = new Date(2026, 11, 17, 12).toISOString()
    server.use(
      accountsHandler(connectedAccountsBody(reconnectSoonYouTube(endsAt)))
        .handler
    )
    const requests: unknown[] = []
    server.use(
      http.post("*/connected-accounts/youtube/login", async ({ request }) => {
        requests.push(await request.json())
        await delay(100)
        return HttpResponse.json({ login_url: LOGIN_ADDRESS })
      })
    )
    const sendTabTo = vi.fn()
    renderPage(sendTabTo)
    const row = await youTubeRow()
    const user = userEvent.setup()
    await user.dblClick(row.getByRole("button", { name: "Reconnect" }))
    expect(
      row.getByRole("button", { name: "Reconnect" }).hasAttribute("disabled")
    ).toBe(true)
    expect(
      row.getByRole("button", { name: "Disconnect" }).hasAttribute("disabled")
    ).toBe(true)
    await waitFor(() => expect(sendTabTo).toHaveBeenCalled())
    expect(requests.length).toBe(1)
    expect(sendTabTo).toHaveBeenCalledTimes(1)
  })

  it("is pressable again when the browser's Back button returns from Google", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    serveLogin()
    const sendTabTo = vi.fn()
    renderPage(sendTabTo)
    const row = await youTubeRow()
    await userEvent.setup().click(row.getByRole("button", { name: "Connect" }))
    await waitFor(() => expect(sendTabTo).toHaveBeenCalled())
    // The tab is on its way to Google, so the button stays off until the page is shown again.
    expect(
      row.getByRole("button", { name: "Connect" }).hasAttribute("disabled")
    ).toBe(true)

    act(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true })
      )
    })
    expect(
      row.getByRole("button", { name: "Connect" }).hasAttribute("disabled")
    ).toBe(false)
  })

  it("shows the API's own words when it refuses", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler,
      http.post("*/connected-accounts/youtube/login", () =>
        HttpResponse.json(
          { error: ACCOUNT_API_ERRORS.KEYS_MISSING },
          { status: 409 }
        )
      )
    )
    const sendTabTo = vi.fn()
    renderPage(sendTabTo)
    const row = await youTubeRow()
    await userEvent.setup().click(row.getByRole("button", { name: "Connect" }))
    expect((await row.findByRole("alert")).textContent).toBe(
      ACCOUNT_API_ERRORS.KEYS_MISSING
    )
    expect(sendTabTo).not.toHaveBeenCalled()
  })

  it("says it couldn't reach Simone when there is no answer, and lets the owner try again", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler,
      http.post("*/connected-accounts/youtube/login", () =>
        HttpResponse.error()
      )
    )
    renderPage()
    const row = await youTubeRow()
    const user = userEvent.setup()
    await user.click(row.getByRole("button", { name: "Connect" }))
    expect((await row.findByRole("alert")).textContent).toBe(
      "Couldn't reach Simone, try again"
    )
    expect(
      row.getByRole("button", { name: "Connect" }).hasAttribute("disabled")
    ).toBe(false)
  })
})

describe("disconnecting", () => {
  it("asks once, then the row refreshes to Not connected", async () => {
    let connected = true
    let disconnects = 0
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          connected ? connectedYouTube() : notConnectedYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/disconnect", async () => {
        disconnects += 1
        await delay(50)
        connected = false
        return new HttpResponse(null, { status: 204 })
      })
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .dblClick(row.getByRole("button", { name: "Disconnect" }))
    expect(await row.findByText("Not connected")).toBeTruthy()
    expect(row.getByRole("button", { name: "Connect" })).toBeTruthy()
    expect(disconnects).toBe(1)
  })

  it("keeps the row and says so when it fails", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(connectedYouTube())).handler,
      http.post("*/connected-accounts/youtube/disconnect", () =>
        HttpResponse.json({ error: "boom" }, { status: 500 })
      )
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Disconnect" }))
    expect((await row.findByRole("alert")).textContent).toBe(
      "Couldn't reach Simone, try again"
    )
    expect(row.getByText(/Connected as subspace/)).toBeTruthy()
    expect(
      row.getByRole("button", { name: "Disconnect" }).hasAttribute("disabled")
    ).toBe(false)
  })
})

describe("refreshing", () => {
  it("asks again when the window regains focus, so a login that ran out shows", async () => {
    let ranOut = false
    const { handler, requests } = accountsHandler(() =>
      connectedAccountsBody(ranOut ? loginRanOutYouTube() : connectedYouTube())
    )
    server.use(handler)
    renderPage()
    const row = await youTubeRow()
    expect(row.getByText(/Connected as subspace/)).toBeTruthy()

    ranOut = true
    act(() => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
    })
    expect(await row.findByText(/Login ran out for subspace/)).toBeTruthy()
    expect(requests.length).toBe(2)
  })

  it("asks again every time the page opens, even with answers already cached", async () => {
    const { handler, requests } = accountsHandler(
      connectedAccountsBody(connectedYouTube())
    )
    server.use(handler)
    const queryClient = makeQueryClient()
    const page = (
      <QueryClientProvider client={queryClient}>
        <ConnectedAccountsPage onNavigate={vi.fn()} sendTabTo={vi.fn()} />
      </QueryClientProvider>
    )
    const first = render(page)
    await youTubeRow()
    first.unmount()

    render(page)
    // The cached answer shows at once, and Simone is asked again behind it.
    expect(screen.getByText(/Connected as subspace/)).toBeTruthy()
    await waitFor(() => expect(requests.length).toBe(2))
  })
})

describe("the sentence above the rows after an action", () => {
  function openedConnected() {
    window.history.replaceState(
      null,
      "",
      "/?page=connected-accounts&login=connected"
    )
  }

  it("Disconnect replaces 'Connected.' with 'Disconnected'", async () => {
    openedConnected()
    let connected = true
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          connected ? connectedYouTube() : notConnectedYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/disconnect", () => {
        connected = false
        return new HttpResponse(null, { status: 204 })
      })
    )
    renderPage()
    const row = await youTubeRow()
    expect((await screen.findByRole("status")).textContent).toBe("Connected.")
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Disconnect" }))
    expect(await row.findByText("Not connected")).toBeTruthy()
    expect(screen.getByRole("status").textContent).toBe("Disconnected")
  })

  it("Switch replaces an old sentence with 'Connected.'", async () => {
    window.history.replaceState(
      null,
      "",
      "/?page=connected-accounts&login=permission_missing"
    )
    let switched = false
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          switched ? connectedYouTube() : otherChannelWaitingYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/switch", () => {
        switched = true
        return new HttpResponse(null, { status: 204 })
      })
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toBe("Connected.")
    )
  })

  it("a failed action clears the sentence and shows only its own error", async () => {
    openedConnected()
    server.use(
      accountsHandler(connectedAccountsBody(connectedYouTube())).handler,
      http.post("*/connected-accounts/youtube/disconnect", () =>
        HttpResponse.json({ error: "boom" }, { status: 500 })
      )
    )
    renderPage()
    const row = await youTubeRow()
    expect((await screen.findByRole("status")).textContent).toBe("Connected.")
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Disconnect" }))
    await row.findByRole("alert")
    expect(screen.getByRole("status").textContent).toBe("")
  })
})

describe("the buttons beside a different channel", () => {
  it("make 'Log in again' the main button and 'Switch to this channel' the plain one", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(otherChannelWaitingYouTube()))
        .handler
    )
    renderPage()
    const row = await youTubeRow()
    const logInAgain = row.getByRole("button", { name: "Log in again" })
    const switchChannel = row.getByRole("button", {
      name: "Switch to this channel",
    })
    expect(logInAgain.className).toContain("raised-main")
    expect(switchChannel.className).not.toContain("raised-main")
  })
})

describe("keyboard focus after a button goes away", () => {
  it("moves to the YouTube heading when Disconnect removes the pressed button", async () => {
    let connected = true
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          connected ? connectedYouTube() : notConnectedYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/disconnect", () => {
        connected = false
        return new HttpResponse(null, { status: 204 })
      })
    )
    renderPage()
    const row = await youTubeRow()
    const user = userEvent.setup()
    await user.click(row.getByRole("button", { name: "Disconnect" }))
    await row.findByText("Not connected")
    const heading = screen.getByRole("heading", { name: "YouTube" })
    await waitFor(() => expect(document.activeElement).toBe(heading))
  })

  it("moves to the YouTube heading when Switch removes the notice", async () => {
    let switched = false
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          switched ? connectedYouTube() : otherChannelWaitingYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/switch", () => {
        switched = true
        return new HttpResponse(null, { status: 204 })
      })
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    await row.findByText(/Connected as subspace/)
    const heading = screen.getByRole("heading", { name: "YouTube" })
    await waitFor(() => expect(document.activeElement).toBe(heading))
  })

  function serveRefusedSwitch() {
    let waiting = true
    const { handler } = accountsHandler(() =>
      connectedAccountsBody(
        waiting ? otherChannelWaitingYouTube() : connectedYouTube()
      )
    )
    server.use(
      handler,
      http.post("*/connected-accounts/youtube/switch", () => {
        waiting = false
        return HttpResponse.json(
          { error: ACCOUNT_API_ERRORS.NO_CHANNEL_WAITING },
          { status: 409 }
        )
      })
    )
  }

  it("moves to the YouTube heading when a refused Switch removes the notice", async () => {
    serveRefusedSwitch()
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    await waitFor(() => expect(row.queryByText(/You logged in to/)).toBeNull())
    const heading = screen.getByRole("heading", { name: "YouTube" })
    await waitFor(() => expect(document.activeElement).toBe(heading))
  })

  it("stays where the owner moved it when the pressed button goes away later", async () => {
    let waiting = true
    server.use(
      accountsHandler(() =>
        connectedAccountsBody(
          waiting ? otherChannelWaitingYouTube() : connectedYouTube()
        )
      ).handler,
      http.post("*/connected-accounts/youtube/switch", () =>
        HttpResponse.error()
      )
    )
    renderPage()
    const row = await youTubeRow()
    await userEvent
      .setup()
      .click(row.getByRole("button", { name: "Switch to this channel" }))
    await row.findByRole("alert")
    const disconnect = row.getByRole("button", { name: "Disconnect" })
    act(() => disconnect.focus())

    waiting = false
    act(() => focusManager.setFocused(true))
    await waitFor(() => expect(row.queryByText(/You logged in to/)).toBeNull())
    expect(document.activeElement).toBe(disconnect)
  })

  it("leaves focus alone when the pressed button is still there after a failure", async () => {
    server.use(
      accountsHandler(connectedAccountsBody(connectedYouTube())).handler,
      http.post("*/connected-accounts/youtube/disconnect", () =>
        HttpResponse.json({ error: "boom" }, { status: 500 })
      )
    )
    renderPage()
    const row = await youTubeRow()
    const button = row.getByRole("button", { name: "Disconnect" })
    await userEvent.setup().click(button)
    await row.findByRole("alert")
    expect(document.activeElement).not.toBe(
      screen.getByRole("heading", { name: "YouTube" })
    )
  })
})

describe("a login running out while the page is open", () => {
  it("asks Simone again every minute, and stops saying 'Connected.' once that is untrue", async () => {
    window.history.replaceState(
      null,
      "",
      "/?page=connected-accounts&login=connected"
    )
    let ranOut = false
    const { handler, requests } = accountsHandler(() =>
      connectedAccountsBody(ranOut ? loginRanOutYouTube() : connectedYouTube())
    )
    server.use(handler)
    // Timers are faked before the page opens, so the page's own timer is the faked one.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderPage()
      const row = await youTubeRow()
      expect(requests.length).toBe(1)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000)
      })
      await waitFor(() => expect(requests.length).toBe(2))
      expect(screen.getByRole("status").textContent).toBe("Connected.")

      ranOut = true
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000)
      })
      expect(await row.findByText(/Login ran out for subspace/)).toBeTruthy()
      expect(requests.length).toBe(3)
      expect(screen.getByRole("status").textContent).toBe("")
    } finally {
      vi.useRealTimers()
    }
  })
})

describe("coming back from Google", () => {
  function openedWithLogin(result: string) {
    window.history.replaceState(
      null,
      "",
      `/?page=connected-accounts&login=${result}`
    )
    const youtube =
      result === "connected" ? connectedYouTube() : notConnectedYouTube()
    server.use(accountsHandler(connectedAccountsBody(youtube)).handler)
  }

  it.each([
    ["connected", "Connected."],
    ["cancelled", "Login cancelled"],
    ["permission_missing", "Simone needs both boxes ticked. Log in again."],
    [
      "no_long_lived_login",
      "Google didn't give Simone a long-lived login. Log in again.",
    ],
    [
      "no_channel",
      "That Google account has no YouTube channel. Log in with one that does.",
    ],
    ["keys_refused", "Google didn't accept the YouTube keys in .env"],
    [
      "google_unreachable",
      "Couldn't reach Google. Check your internet and try again.",
    ],
    ["google_refused", "The login didn't work. Try again."],
  ])(
    "%s becomes one plain sentence in a status region",
    async (result, sentence) => {
      openedWithLogin(result)
      renderPage()
      expect((await screen.findByRole("status")).textContent).toBe(sentence)
    }
  )

  it.each(["other_channel", "something_new", "%3Cb%3Ehi%3C%2Fb%3E"])(
    "%s shows no sentence",
    async (result) => {
      openedWithLogin(result)
      renderPage()
      await youTubeRow()
      expect(screen.getByRole("status").textContent).toBe("")
    }
  )

  it("is removed from the address in place, keeping the page and other words", async () => {
    window.history.replaceState(
      null,
      "",
      "/?mock=flaky&page=connected-accounts&login=cancelled"
    )
    server.use(
      accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
    )
    const entries = window.history.length
    renderPage()
    await screen.findByText("Login cancelled")
    expect(window.location.search).toBe("?mock=flaky&page=connected-accounts")
    expect(window.history.length).toBe(entries)
  })

  it("is shown once: a reload of the cleaned address says nothing", async () => {
    openedWithLogin("cancelled")
    const first = renderPage()
    await screen.findByText("Login cancelled")
    first.unmount()

    renderPage()
    await youTubeRow()
    expect(screen.queryByText("Login cancelled")).toBeNull()
    expect(screen.getByRole("status").textContent).toBe("")
  })

  it("survives React StrictMode running everything twice", async () => {
    openedWithLogin("permission_missing")
    render(
      <StrictMode>
        <QueryClientProvider client={makeQueryClient()}>
          <ConnectedAccountsPage onNavigate={vi.fn()} sendTabTo={vi.fn()} />
        </QueryClientProvider>
      </StrictMode>
    )
    expect(
      await screen.findByText("Simone needs both boxes ticked. Log in again.")
    ).toBeTruthy()
    expect(window.location.search).toBe("?page=connected-accounts")
  })

  it("shows other_channel through the row, not a sentence", async () => {
    window.history.replaceState(
      null,
      "",
      "/?page=connected-accounts&login=other_channel"
    )
    server.use(
      accountsHandler(connectedAccountsBody(otherChannelWaitingYouTube()))
        .handler
    )
    renderPage()
    const row = await youTubeRow()
    expect(row.getByText(/You logged in to @second_channel/)).toBeTruthy()
    expect(screen.getByRole("status").textContent).toBe("")
  })
})
