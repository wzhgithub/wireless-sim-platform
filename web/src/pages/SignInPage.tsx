/**
 * The page a visitor who is not signed in sees: what the console is for, and a form for a username
 * and a password.
 *
 * The gateway answers every refused sign-in with one message that does not say whether the name or
 * the password was wrong; the page answers the user the same way.
 */

import { Link2, Lock, Radar, Send, User } from "lucide-react"
import { useState } from "react"
import type { FormEvent, ReactElement } from "react"
import { Navigate } from "react-router-dom"
import { GatewayUnreachableError, NotSignedInError } from "../api/gatewayClient"
import { CONSOLE_HOME_PATH } from "./registry"
import { useSession } from "../session/SessionContext"
import { AlertNotice, Button, Input, LabeledField, PasswordInput } from "../ui/kit"

const REFUSED_MESSAGE = "用户名或口令不正确。"
const UNREACHABLE_MESSAGE = "无法连接网关，请检查网络后重试。"
const FAILED_MESSAGE = "登录失败，请稍后重试。"

/** What the console does, for someone at the door: a sentence and what it names. */
const OFFERS: readonly { readonly icon: ReactElement; readonly title: string; readonly text: string }[] = [
  {
    icon: <Send />,
    title: "提交场景与试验",
    text: "在画布上编排网络，或上传一份规格；一次提交，或成批扫描参数。",
  },
  {
    icon: <Link2 />,
    title: "查看结果与图表",
    text: "送达率、信噪比与失败原因，每次运行都有可下载的原始记录。",
  },
  {
    icon: <Lock />,
    title: "可复现的运行",
    text: "每个结果都记下它的种子与决策，随时按记录重放或重新执行。",
  },
]

/** The console's mark, as it stands on the sign-in page. */
function Brand(): ReactElement {
  return (
    <span className="flex items-center gap-3">
      <span
        aria-hidden="true"
        className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-linear-to-br from-indigo-500 via-violet-500 to-fuchsia-500 text-white shadow-[0_8px_24px_-6px_rgb(129_140_248/0.8)] [&_svg]:size-5"
      >
        <Radar />
      </span>
      <span className="text-base leading-none font-semibold tracking-tight">无线仿真控制台</span>
    </span>
  )
}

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
    <main className="grid min-h-svh bg-background lg:grid-cols-[1.05fr_1fr]">
      {/* What the console is for: on a wide window, beside the form. */}
      <aside className="relative isolate hidden overflow-hidden bg-zinc-950 p-10 text-zinc-50 lg:flex lg:flex-col lg:justify-between xl:p-14">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 -z-10 [background-image:linear-gradient(to_right,rgb(255_255_255/0.045)_1px,transparent_1px),linear-gradient(to_bottom,rgb(255_255_255/0.045)_1px,transparent_1px)] [background-size:44px_44px] [mask-image:radial-gradient(ellipse_at_top,black,transparent_75%)]"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-40 left-1/3 -z-10 size-[520px] -translate-x-1/2 rounded-full bg-indigo-600/45 blur-[120px]"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute right-0 -bottom-40 -z-10 size-[460px] rounded-full bg-fuchsia-600/35 blur-[130px]"
        />
        <Brand />
        <div className="max-w-md">
          <h2 className="text-4xl leading-[1.15] font-semibold tracking-tight text-white">
            在浏览器里
            <br />
            运行无线网络仿真
          </h2>
          <p className="mt-5 text-base leading-7 text-zinc-400">
            从场景编排、参数扫描到结果查看，由计算主机上的网关统一受理，每次运行都可以复现。
          </p>
          <ul className="mt-9 flex flex-col gap-4">
            {OFFERS.map((offer) => (
              <li key={offer.title} className="flex items-start gap-3.5">
                <span
                  aria-hidden="true"
                  className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-white/[0.06] text-indigo-300 ring-1 ring-inset ring-white/10 [&_svg]:size-4"
                >
                  {offer.icon}
                </span>
                <span className="flex flex-col gap-0.5">
                  <span className="text-sm leading-5 font-medium text-zinc-100">{offer.title}</span>
                  <span className="text-sm leading-5 text-zinc-400">{offer.text}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
        <p className="text-xs text-zinc-400">Remote Job Gateway · 场景 / 试验 / 作业 / 运行记录</p>
      </aside>

      <div className="flex items-center justify-center px-6 py-12 sm:px-10">
        <div className="flex w-full max-w-[368px] flex-col">
          <div className="mb-10 text-foreground lg:hidden">
            <Brand />
          </div>
          <h1 className="text-2xl leading-8 font-semibold tracking-tight text-foreground">登录</h1>
          <p className="mt-1.5 text-sm leading-6 text-muted-foreground">请输入用户名和口令，进入无线仿真控制台。</p>

          <form className="mt-7 flex flex-col gap-5" onSubmit={handleSubmit}>
            <LabeledField label="用户名">
              <Input
                name="username"
                type="text"
                autoComplete="username"
                placeholder="请输入用户名"
                prefix={<User />}
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                disabled={sending}
                required
              />
            </LabeledField>
            <LabeledField label="口令">
              <PasswordInput
                name="password"
                autoComplete="current-password"
                placeholder="请输入口令"
                prefix={<Lock />}
                value={typedPassword}
                onChange={(event) => setTypedPassword(event.target.value)}
                disabled={sending}
                required
              />
            </LabeledField>
            <Button type="submit" size="lg" className="mt-1 w-full" loading={sending} disabled={sending}>
              {sending ? "正在登录…" : "登录"}
            </Button>
            {error !== null && <AlertNotice>{error}</AlertNotice>}
          </form>
          <p className="mt-10 text-xs leading-5 text-muted-foreground">
            账号由管理员创建。第一次部署时，在计算主机上用命令行创建第一个管理员。
          </p>
        </div>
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
