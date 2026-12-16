import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it } from "vitest"

import { App } from "@/App"
import { accountsHandler, listHandler } from "@/mocks/handlers"
import {
  briefItem,
  briefList,
  connectedAccountsBody,
  notConnectedYouTube,
  readyCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

afterEach(() => {
  window.history.replaceState(null, "", "/")
})

function serveBoardAndAccounts() {
  server.use(
    listHandler(
      briefList([
        briefItem({ id: "b_1", topic: "Honey bees", card: readyCard(5) }),
      ])
    ),
    accountsHandler(connectedAccountsBody(notConnectedYouTube())).handler
  )
}

async function goBackInTheBrowser() {
  await act(async () => {
    window.history.back()
    await new Promise((resolve) => setTimeout(resolve, 20))
  })
}

describe("the Connected accounts link", () => {
  it("sits in the board's header beside Add topic", async () => {
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    const addTopic = await screen.findByRole("button", { name: "Add topic" })
    const link = screen.getByRole("link", { name: "Connected accounts" })
    expect(addTopic.parentElement).toBe(link.parentElement)
    expect(link.getAttribute("href")).toBe("/?page=connected-accounts")
  })

  it("opens the page, puts it in the address, and a link goes back to the board", async () => {
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    const user = userEvent.setup()
    await user.click(
      await screen.findByRole("link", { name: "Connected accounts" })
    )
    expect(
      await screen.findByRole("heading", { name: "Connected accounts" })
    ).toBeTruthy()
    expect(window.location.search).toBe("?page=connected-accounts")
    expect(screen.queryByText("Honey bees")).toBeNull()

    await user.click(screen.getByRole("link", { name: "Back to the board" }))
    expect(await screen.findByText("Honey bees")).toBeTruthy()
    expect(window.location.search).toBe("")
    expect(
      screen.queryByRole("heading", { name: "Connected accounts" })
    ).toBeNull()
  })

  it("opens on load for ?page=connected-accounts, so a reload stays there", async () => {
    window.history.replaceState(null, "", "/?page=connected-accounts")
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    expect(
      await screen.findByRole("heading", { name: "Connected accounts" })
    ).toBeTruthy()
    expect(
      (await screen.findByRole("heading", { name: "YouTube" })).closest("li")
    ).toBeTruthy()
  })
})

describe("the browser's Back button", () => {
  it("returns from the page to the board, and Forward goes on to the page", async () => {
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    await userEvent
      .setup()
      .click(await screen.findByRole("link", { name: "Connected accounts" }))
    await screen.findByRole("heading", { name: "Connected accounts" })

    await goBackInTheBrowser()
    expect(await screen.findByText("Honey bees")).toBeTruthy()
    expect(window.location.search).toBe("")

    await act(async () => {
      window.history.forward()
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(
      await screen.findByRole("heading", { name: "Connected accounts" })
    ).toBeTruthy()
  })

  it("after a back-to-the-board link, goes back to the page that was open", async () => {
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    const user = userEvent.setup()
    await user.click(
      await screen.findByRole("link", { name: "Connected accounts" })
    )
    await user.click(
      await screen.findByRole("link", { name: "Back to the board" })
    )
    await screen.findByText("Honey bees")
    await goBackInTheBrowser()
    expect(
      await screen.findByRole("heading", { name: "Connected accounts" })
    ).toBeTruthy()
  })
})

describe("keyboard focus", () => {
  it("moves to the page's heading when the page changes, both ways", async () => {
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    const user = userEvent.setup()
    await user.click(
      await screen.findByRole("link", { name: "Connected accounts" })
    )
    const accountsHeading = await screen.findByRole("heading", {
      name: "Connected accounts",
    })
    await waitFor(() => expect(document.activeElement).toBe(accountsHeading))

    await user.click(screen.getByRole("link", { name: "Back to the board" }))
    const boardHeading = await screen.findByRole("heading", { name: "Simone" })
    await waitFor(() => expect(document.activeElement).toBe(boardHeading))
  })

  it("also moves with the browser's Back button", async () => {
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    await userEvent
      .setup()
      .click(await screen.findByRole("link", { name: "Connected accounts" }))
    await screen.findByRole("heading", { name: "Connected accounts" })
    await goBackInTheBrowser()
    const boardHeading = await screen.findByRole("heading", { name: "Simone" })
    await waitFor(() => expect(document.activeElement).toBe(boardHeading))
  })

  it("is left alone on first load, so a reload doesn't steal it from the page", async () => {
    window.history.replaceState(null, "", "/?page=connected-accounts")
    serveBoardAndAccounts()
    renderWithQuery(<App />)
    const heading = await screen.findByRole("heading", {
      name: "Connected accounts",
    })
    expect(document.activeElement).not.toBe(heading)
    expect(within(document.body).getByRole("main")).toBeTruthy()
  })
})
