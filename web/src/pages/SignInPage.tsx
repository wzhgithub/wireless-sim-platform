import { useState } from "react"
import type { FormEvent, ReactElement } from "react"
import { Navigate } from "react-router-dom"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../api/gatewayClient"
import { CONSOLE_HOME_PATH } from "./registry"
import { useSession } from "../session/SessionContext"

// The gateway answers every refused sign-in with one message that does not say
// whether the name or the password was wrong; the page answers the user the same way.
const REFUSED_MESSAGE = "用户名或口令不正确。"
const UNREACHABLE_MESSAGE = "无法连接网关，请检查网络后重试。"
const FAILED_MESSAGE = "登录失败，请稍后重试。"

/** The page a visitor who is not signed in sees. */
export function SignInPage(): ReactElement {
  const { user, signIn } = useSession()
  const [username, setUsername] = useState("")
  const [typedPassword, setTypedPassword] = useState("")
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (user !== null) {
    return <Navigate to={CONSOLE_HOME_PATH} replace />
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault()
    if (sending) {
      return
    }
    setSending(true)
    setError(null)
    try {
      await signIn(username, typedPassword)
    } catch (caught) {
      setError(messageOf(caught))
    } finally {
      setSending(false)
    }
  }

  return (
    <main className="sign-in">
      <h1>登录</h1>
      <p>请输入用户名和口令，进入无线仿真控制台。</p>
      <form onSubmit={handleSubmit}>
        <label htmlFor="sign-in-username">用户名</label>
        <input
          id="sign-in-username"
          name="username"
          type="text"
          autoComplete="username"
          value={username}
          onChange={(event) => setUsername(event.target.value)}
          disabled={sending}
          required
        />
        <label htmlFor="sign-in-password">口令</label>
        <input
          id="sign-in-password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={typedPassword}
          onChange={(event) => setTypedPassword(event.target.value)}
          disabled={sending}
          required
        />
        <button type="submit" disabled={sending}>
          {sending ? "正在登录…" : "登录"}
        </button>
        {error !== null && <p role="alert">{error}</p>}
      </form>
    </main>
  )
}

function messageOf(caught: unknown): string {
  if (caught instanceof GatewayUnreachableError) {
    return UNREACHABLE_MESSAGE
  }
  if (caught instanceof NotSignedInError) {
    // The gateway deliberately does not say which one was wrong.
    return REFUSED_MESSAGE
  }
  if (caught instanceof GatewayError) {
    return FAILED_MESSAGE
  }
  return FAILED_MESSAGE
}
