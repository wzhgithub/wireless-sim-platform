/**
 * One timestamp a record carries, as the user reads it: their own local time,
 * to the second. An instant the browser cannot parse is shown as it arrived,
 * never as a blank.
 */

/** Formats a UTC ISO-8601 instant as the user's local "YYYY-MM-DD HH:mm:ss". */
export function formatTimestamp(instant: string): string {
  const moment = new Date(instant)
  if (Number.isNaN(moment.getTime())) {
    return instant
  }
  const pad = (value: number): string => String(value).padStart(2, "0")
  return (
    `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ` +
    `${pad(moment.getHours())}:${pad(moment.getMinutes())}:${pad(moment.getSeconds())}`
  )
}
