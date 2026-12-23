/**
 * The text a page shows for an instant, in the zone every test runs in.
 *
 * The gateway writes every instant in UTC, and the console shows it in the time zone of the
 * person reading it. Every test runs in one fixed zone (src/testing/setup.ts), so a test that
 * looks for a time on a page finds the same text on every machine. This module states that
 * zone once and turns an instant into the text the console's formatter produces there.
 */

/** The zone every test runs in: one with a whole-hour offset from UTC, east of it. */
export const TEST_TIME_ZONE = "Asia/Shanghai"

/**
 * The text a page shows for an instant the gateway wrote in UTC, when it is read in the zone
 * the tests run in: "YYYY-MM-DD HH:mm:ss".
 */
export function localTextOf(instantInUtc: string): string {
  const moment = new Date(instantInUtc)
  if (Number.isNaN(moment.getTime())) {
    throw new Error(`not an instant: ${instantInUtc}`)
  }
  const pad = (value: number): string => String(value).padStart(2, "0")
  return (
    `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ` +
    `${pad(moment.getHours())}:${pad(moment.getMinutes())}:${pad(moment.getSeconds())}`
  )
}
