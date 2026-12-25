/**
 * Where a reading lies on the scale a chart draws it on. The readings are the platform's, and may
 * be as far apart as numbers can be; the distance between the lowest and the highest of them is
 * then not a number a calculation can divide by. A chart places a reading by comparing it with the
 * ends of the scale in proportion, which holds for every pair of finite numbers.
 */

/**
 * Where `value` lies between `low` and `high`: 0 at `low`, 1 at `high`, and between them its share
 * of the way. Where every one is the same, the middle. Null where the value or an end of the scale
 * is not a finite number, since there is then no place on the chart to draw it at.
 */
export function placeBetween(value: number, low: number, high: number): number | null {
  if (!Number.isFinite(value) || !Number.isFinite(low) || !Number.isFinite(high)) {
    return null
  }
  // Both ends are measured in units of the larger of them, which keeps every number here small.
  const unit = Math.max(Math.abs(low), Math.abs(high))
  if (!(unit > 0)) {
    return 0.5
  }
  const span = high / unit - low / unit
  if (!(span > 0)) {
    return 0.5
  }
  return Math.min(1, Math.max(0, (value / unit - low / unit) / span))
}
