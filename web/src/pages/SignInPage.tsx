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
import { cn } from "../lib/utils"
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

/** The console's mark, as it stands on the sign-in page: a tile in the accent's gradient. */
function Brand(): ReactElement {
  return (
    <span className="flex items-center gap-3">
      <span
        aria-hidden="true"
        className="flex size-[45px] shrink-0 items-center justify-center rounded-mark bg-[image:var(--brand-gradient)] text-white shadow-mark [&_svg]:size-[29px]"
      >
        <Radar />
      </span>
      <span className="text-h1 font-heading tracking-[0.6px] text-foreground">无线仿真控制台</span>
    </span>
  )
}

/** What one of the console's offers is drawn on: the tint of its meaning, and the colour of its mark. */
const TINT_OF_OFFER: readonly (readonly [ground: string, mark: string])[] = [
  ["bg-blue-soft", "text-blue"],
  ["bg-purple-soft", "text-purple"],
  ["bg-teal-soft", "text-teal"],
]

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
    <main className="grid min-h-svh bg-background lg:grid-cols-[1.1fr_1fr]">
      {/* What the console is for: on a wide window, beside the form. */}
      <aside className="hidden flex-col justify-between gap-10 p-10 lg:flex xl:p-16">
        <Brand />
        <div className="flex max-w-xl flex-col gap-7">
          <div>
            <h2 className="text-figure-lg font-heading tracking-[-0.6px] text-foreground">
              在浏览器里
              <br />
              运行无线网络仿真
            </h2>
            <p className="mt-3 max-w-lg text-sm leading-6 text-muted-foreground">
              从场景编排、参数扫描到结果查看，由计算主机上的网关统一受理，每次运行都可以复现。
            </p>
          </div>
          <ul className="flex flex-col gap-3">
            {OFFERS.map((offer, index) => {
              const [ground, mark] = TINT_OF_OFFER[index] ?? TINT_OF_OFFER[0]!
              return (
                <li key={offer.title} className={cn("flex items-start gap-3 rounded-panel p-4", ground)}>
                  <span aria-hidden="true" className={cn("mt-0.5 flex size-[18px] shrink-0 items-center", mark)}>
                    {offer.icon}
                  </span>
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-sm leading-5 font-semibold text-foreground">{offer.title}</span>
                    <span className="text-control leading-5 text-muted-foreground">{offer.text}</span>
                  </span>
                </li>
              )
            })}
          </ul>
        </div>
        <p className="text-xs leading-5 text-muted-foreground">Remote Job Gateway · 场景 / 试验 / 作业 / 运行记录</p>
      </aside>

      <div className="flex items-center justify-center px-6 py-12 sm:px-10">
        {/* The form on a white panel, set off from the page by a hairline and a soft shadow. */}
        <section className="flex w-full max-w-[420px] flex-col rounded-panel border border-border bg-card p-8 shadow-card">
          <div className="mb-8 lg:hidden">
            <Brand />
          </div>
          <h1 className="text-h1 font-heading tracking-[0.6px] text-foreground">登录</h1>
          <p className="mt-1.5 text-sm leading-6 text-muted-foreground">请输入用户名和口令，进入无线仿真控制台。</p>

          <form className="mt-6 flex flex-col gap-5" onSubmit={handleSubmit}>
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
          <p className="mt-8 text-xs leading-5 text-muted-foreground">
            账号由管理员创建。第一次部署时，在计算主机上用命令行创建第一个管理员。
          </p>
        </section>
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
