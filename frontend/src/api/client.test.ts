import { delay, http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { listAllBriefsGet } from "@/api/generated"
import { server } from "@/test/server"

import { withTimeout } from "./timeout"

describe("the generated client under the test setup", () => {
  it("reads the list through MSW with the timeout signal attached", async () => {
    server.use(
      http.get("*/briefs", ({ request }) =>
        HttpResponse.json({
          items: [],
          next_cursor: new URL(request.url).searchParams.get("limit"),
        })
      )
    )

    const { data } = await listAllBriefsGet({
      query: { limit: 100 },
      signal: withTimeout(new AbortController().signal),
      throwOnError: true,
    })

    expect(data.items).toEqual([])
    expect(data.next_cursor).toBe("100")
  })

  it("throws on a non-2xx answer when asked to", async () => {
    server.use(
      http.get("*/briefs", () =>
        HttpResponse.json({ error: "server is not running" }, { status: 503 })
      )
    )

    await expect(listAllBriefsGet({ throwOnError: true })).rejects.toBeTruthy()
  })

  it("throws when the network fails", async () => {
    server.use(http.get("*/briefs", () => HttpResponse.error()))

    await expect(listAllBriefsGet({ throwOnError: true })).rejects.toBeTruthy()
  })

  it("gives up on a request that never answers once the timeout passes", async () => {
    server.use(
      http.get("*/briefs", async () => {
        await delay("infinite")
        return HttpResponse.json({ items: [], next_cursor: null })
      })
    )

    await expect(
      listAllBriefsGet({
        signal: withTimeout(new AbortController().signal, 50),
        throwOnError: true,
      })
    ).rejects.toMatchObject({ name: "TimeoutError" })
  })
})
