import { delay, http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { server } from "@/test/server"

import {
  ADD_TOPIC_UNREACHABLE,
  addTopicFailureMessage,
  isErrorOut,
  postTopic,
} from "./addTopic"

describe("isErrorOut", () => {
  it("accepts the API's error body", () => {
    expect(isErrorOut({ error: "server is not running" })).toBe(true)
  })

  it("rejects anything else", () => {
    for (const value of [
      null,
      undefined,
      "server is not running",
      {},
      { error: 3 },
      { detail: "x" },
      [],
    ]) {
      expect(isErrorOut(value)).toBe(false)
    }
  })
})

/** What the Add topic box would say about a POST answered by `handler`. */
async function failureFor(
  handler: Parameters<typeof server.use>[0],
  timeoutMs?: number
) {
  server.use(handler)
  try {
    await postTopic("Volcano lightning", timeoutMs)
  } catch (error) {
    return addTopicFailureMessage(error)
  }
  throw new Error("the POST was expected to fail")
}

describe("postTopic", () => {
  it("returns the new brief on 202", async () => {
    server.use(
      http.post("*/briefs", () =>
        HttpResponse.json({ id: "b_9", status: "running" }, { status: 202 })
      )
    )
    expect(await postTopic("Volcano lightning")).toEqual({
      id: "b_9",
      status: "running",
    })
  })

  it("sends the topic as typed", async () => {
    const bodies: unknown[] = []
    server.use(
      http.post("*/briefs", async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(
          { id: "b_9", status: "running" },
          { status: 202 }
        )
      })
    )
    await postTopic("Volcano lightning")
    expect(bodies).toEqual([{ topic: "Volcano lightning" }])
  })

  it("passes on the API's own words for a 400 or a 503", async () => {
    expect(
      await failureFor(
        http.post("*/briefs", () =>
          HttpResponse.json(
            { error: "topic must be 1–200 characters" },
            { status: 400 }
          )
        )
      )
    ).toBe("topic must be 1–200 characters")
    expect(
      await failureFor(
        http.post("*/briefs", () =>
          HttpResponse.json(
            { error: "server is shutting down" },
            { status: 503 }
          )
        )
      )
    ).toBe("server is shutting down")
  })

  it("says it couldn't reach Simone for anything else", async () => {
    const otherFailures = [
      // a 500 carries an { error } body too, but it isn't a rejection of the topic
      http.post("*/briefs", () =>
        HttpResponse.json({ error: "internal error" }, { status: 500 })
      ),
      http.post("*/briefs", () => HttpResponse.error()),
      http.post("*/briefs", () =>
        HttpResponse.text("<html>bad gateway</html>", { status: 503 })
      ),
      http.post("*/briefs", () =>
        HttpResponse.json({ detail: "nope" }, { status: 400 })
      ),
    ]
    for (const handler of otherFailures) {
      expect(await failureFor(handler)).toBe(ADD_TOPIC_UNREACHABLE)
    }
  })

  it("gives up on a POST that never answers once the timeout passes", async () => {
    expect(
      await failureFor(
        http.post("*/briefs", async () => {
          await delay("infinite")
          return HttpResponse.json({ id: "b_9", status: "running" })
        }),
        50
      )
    ).toBe(ADD_TOPIC_UNREACHABLE)
  })
})
