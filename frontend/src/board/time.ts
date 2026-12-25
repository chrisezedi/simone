import type { CardTimes } from "@/api/generated"
import { useEffect, useState } from "react"

/** "Started 3 min ago", counted from when the topic was added (queue time included). */
export function startedAgo(createdAt: string, now: number): string {
  const minutes = Math.max(
    0,
    Math.floor((now - Date.parse(createdAt)) / 60_000)
  )
  if (minutes < 1) return "Started just now"
  if (minutes < 60) return `Started ${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest === 0
    ? `Started ${hours} h ago`
    : `Started ${hours} h ${rest} min ago`
}

/** The current time, refreshed on an interval, so relative times move even when the list doesn't. */
export function useNow(intervalMs = 15_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(timer)
  }, [intervalMs])
  return now
}

const pad = (value: number) => String(value).padStart(2, "0")

/** "14:32", in the viewer's own time zone. */
export function clockTime(at: number | Date): string {
  const date = new Date(at)
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
]

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]

/** "Thu 17 Dec", in the viewer's own time zone. */
export function weekdayAndDate(at: string): string {
  const date = new Date(at)
  return `${WEEKDAYS[date.getDay()] ?? ""} ${date.getDate()} ${MONTHS[date.getMonth()] ?? ""}`
}

/** "29 Nov, 14:32", in the viewer's own time zone. */
export function dayAndTime(at: string): string {
  const date = new Date(at)
  return `${date.getDate()} ${MONTHS[date.getMonth()] ?? ""}, ${clockTime(date)}`
}

/** "4 min", "under a minute" or "1 h 5 min": how long a run took. */
export function duration(fromIso: string, toIso: string): string {
  const minutes = Math.max(
    0,
    Math.round((Date.parse(toIso) - Date.parse(fromIso)) / 60_000)
  )
  if (minutes < 1) return "under a minute"
  if (minutes < 60) return `${minutes} min`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`
}

/** "50 s", "4 min" or "1 h 5 min": how long a stage, or the whole card, took. */
export function secondsAsTime(seconds: number): string {
  if (seconds < 59.5) return `${Math.round(seconds)} s`
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes} min`
  const rest = minutes % 60
  const hours = Math.floor(minutes / 60)
  return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`
}

/** "Finished 29 Nov, 14:36 (took 4 min)", from `finished_at` (never `updated_at`). */
export function finishedLine(createdAt: string, finishedAt: string): string {
  return `Finished ${dayAndTime(finishedAt)} (took ${duration(createdAt, finishedAt)})`
}

/** "Research 6 min, Script 50 s, Video 28 min": the finished stages; `null` when there are none. */
export function timePerStage(
  times: CardTimes | null | undefined
): string | null {
  if (times === null || times === undefined) return null
  const stages: [string, number | null][] = [
    ["Research", times.research_seconds],
    ["Script", times.script_seconds],
    ["Video", times.video_seconds],
  ]
  const finished = stages.flatMap(([name, seconds]) =>
    seconds === null ? [] : [`${name} ${secondsAsTime(seconds)}`]
  )
  return finished.length === 0 ? null : finished.join(", ")
}
