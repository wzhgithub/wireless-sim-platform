import type { ReactElement } from "react"
import { Link } from "react-router-dom"

/** What an unknown address inside the console shows: the notice and the way back. */
export function NotFoundPage(): ReactElement {
  return (
    <section className="not-found">
      <h1>页面不存在</h1>
      <p>您打开的地址在控制台中不存在。</p>
      <p>
        <Link to="/">返回首页</Link>
      </p>
    </section>
  )
}
