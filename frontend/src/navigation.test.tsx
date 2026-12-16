import { act, render, renderHook, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"

import { PageLink } from "./PageLink"
import {
  addressForPage,
  pageFromAddress,
  removeLoginFromAddress,
  usePage,
} from "./navigation"

afterEach(() => {
  window.history.replaceState(null, "", "/")
})

describe("pageFromAddress", () => {
  it("is the Connected accounts page only for ?page=connected-accounts", () => {
    expect(pageFromAddress("?page=connected-accounts")).toBe(
      "connected-accounts"
    )
    expect(pageFromAddress("?login=cancelled&page=connected-accounts")).toBe(
      "connected-accounts"
    )
  })

  it("is the board for anything else", () => {
    expect(pageFromAddress("")).toBe("board")
    expect(pageFromAddress("?page=somewhere")).toBe("board")
    expect(pageFromAddress("?mock=flaky")).toBe("board")
  })
})

describe("addressForPage", () => {
  it("adds the page to the address and keeps the other words", () => {
    expect(addressForPage("connected-accounts", "/", "?mock=flaky")).toBe(
      "/?mock=flaky&page=connected-accounts"
    )
  })

  it("removes the page and any login word for the board, keeping the rest", () => {
    expect(
      addressForPage(
        "board",
        "/",
        "?mock=flaky&page=connected-accounts&login=cancelled"
      )
    ).toBe("/?mock=flaky")
    expect(addressForPage("board", "/", "?page=connected-accounts")).toBe("/")
  })
})

describe("removeLoginFromAddress", () => {
  it("removes only the login word, in place", () => {
    window.history.replaceState(
      null,
      "",
      "/?mock=flaky&page=connected-accounts&login=connected"
    )
    const lengthBefore = window.history.length
    removeLoginFromAddress()
    expect(window.location.search).toBe("?mock=flaky&page=connected-accounts")
    expect(window.history.length).toBe(lengthBefore)
  })

  it("does nothing when there is no login word", () => {
    window.history.replaceState(null, "", "/?page=connected-accounts")
    const replace = vi.spyOn(window.history, "replaceState")
    removeLoginFromAddress()
    expect(replace).not.toHaveBeenCalled()
    replace.mockRestore()
  })
})

describe("usePage", () => {
  it("starts on the page in the address", () => {
    window.history.replaceState(null, "", "/?page=connected-accounts")
    const { result } = renderHook(() => usePage())
    expect(result.current.page).toBe("connected-accounts")
  })

  it("goes to a page by adding a history entry, and follows the Back button", async () => {
    const { result } = renderHook(() => usePage())
    expect(result.current.page).toBe("board")
    const entriesBefore = window.history.length

    act(() => result.current.goTo("connected-accounts"))
    expect(result.current.page).toBe("connected-accounts")
    expect(window.location.search).toBe("?page=connected-accounts")
    expect(window.history.length).toBe(entriesBefore + 1)

    await act(async () => {
      window.history.back()
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(result.current.page).toBe("board")
    expect(window.location.search).toBe("")
  })
})

describe("PageLink", () => {
  it("is a real link to the page's address, and goes there without reloading", async () => {
    const goTo = vi.fn()
    render(
      <PageLink page="connected-accounts" onNavigate={goTo}>
        Connected accounts
      </PageLink>
    )
    const link = screen.getByRole("link", { name: "Connected accounts" })
    expect(link.getAttribute("href")).toBe("/?page=connected-accounts")
    await userEvent.setup().click(link)
    expect(goTo).toHaveBeenCalledWith("connected-accounts")
  })

  it("leaves a click with a modifier key to the browser (a new tab)", async () => {
    const goTo = vi.fn()
    render(
      <PageLink page="connected-accounts" onNavigate={goTo}>
        Connected accounts
      </PageLink>
    )
    const user = userEvent.setup()
    await user.keyboard("{Control>}")
    await user.click(screen.getByRole("link"))
    expect(goTo).not.toHaveBeenCalled()
  })
})
