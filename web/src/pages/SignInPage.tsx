/**
 * The page a visitor who is not signed in sees: the console's name, and a form
 * for a username and a password.
 */

import { useState } from "react"
import type { FormEvent, ReactElement } from "react"
import { Navigate } from "react-router-dom"
import { LockOutlined, RadarChartOutlined, UserOutlined } from "@ant-design/icons"
import { Alert, Input } from "antd"
import { GatewayUnreachableError, NotSignedInError } from "../api/gatewayClient"
import { Button } from "../ui/kit"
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
      <div className="sign-in-card">
        <div className="sign-in-brand">
          <span className="console-mark" aria-hidden="true">
            <RadarChartOutlined />
          </span>
          <span className="sign-in-console-name">无线仿真控制台</span>
        </div>
        <h1>登录</h1>
        <p className="sign-in-lead">请输入用户名和口令，进入无线仿真控制台。</p>
        <form onSubmit={handleSubmit}>
          <label htmlFor="sign-in-username">用户名</label>
          <Input
            id="sign-in-username"
            name="username"
            type="text"
            autoComplete="username"
            placeholder="请输入用户名"
            prefix={
              <span aria-hidden="true">
                <UserOutlined />
              </span>
            }
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            disabled={sending}
            required
          />
          <label htmlFor="sign-in-password">口令</label>
          <Input.Password
            id="sign-in-password"
            name="password"
            autoComplete="current-password"
            placeholder="请输入口令"
            prefix={
              <span aria-hidden="true">
                <LockOutlined />
              </span>
            }
            value={typedPassword}
            onChange={(event) => setTypedPassword(event.target.value)}
            disabled={sending}
            required
          />
          <Button
            className="sign-in-form-button"
            type="primary"
            htmlType="submit"
            block
            disabled={sending}
          >
            {sending ? "正在登录…" : "登录"}
          </Button>
          {error !== null && <Alert type="error" showIcon message={error} />}
        </form>
      </div>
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
  return FAILED_MESSAGE
}
