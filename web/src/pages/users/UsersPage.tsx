import { Fragment, useCallback, useEffect, useState } from "react"
import type { FormEvent, ReactElement } from "react"
import { Input, PasswordInput, SuccessNotice } from "../../ui/kit"
import type { SignedInUser } from "../../api/gatewayClient"
import { GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
import {
  AlertNotice,
  Badge,
  Button,
  CheckField,
  DataTable,
  FormActions,
  LabeledField,
  PageHeader,
  Panel,
  StatusTag,
} from "../../ui/kit"
import { LoadingNotice } from "../../results/RequestStates"
import { formatTimestamp } from "../audit/timeFormat"
import { UserTokens } from "./UserTokens"
import { createUser, listUsers, patchUser, refusalOf } from "./userApi"
import type { Refusal } from "./userApi"
import "./users.css"

/**
 * The 用户 page, an administrator's alone: every account as a table (its name,
 * whether it administrates, whether it is active, when it was created), and,
 * beside it on a wide window, the form that opens an account. On each row, the
 * actions that reset a password, deactivate or reactivate, grant or revoke the administrator
 * role — each one behind a confirmation that says what it will also do, since
 * resetting a password or deactivating ends that user's sessions and revokes their tokens —
 * and, beneath a row, the account's access tokens; the form's main action sits
 * at its foot, on the right. The gateway refuses an
 * administrator who would remove their own role; the page shows that refusal
 * and keeps the account as it was.
 */

type OpenPanel = "reset-password" | "active" | "admin" | "tokens" | null

export function UsersPage(): ReactElement {
  const client = useGatewayClient()
  const [users, setUsers] = useState<SignedInUser[] | null>(null)
  const [initial, setInitial] = useState(true)
  const [loadError, setLoadError] = useState<Refusal | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [username, setUsername] = useState("")
  const [typedPassword, setTypedPassword] = useState("")
  const [confirmedPassword, setConfirmedPassword] = useState("")
  const [isAdmin, setIsAdmin] = useState(false)
  const [creating, setCreating] = useState(false)
  const [formError, setFormError] = useState<Refusal | null>(null)

  const load = useCallback(async (): Promise<void> => {
    setInitial(true)
    setLoadError(null)
    try {
      const list = await listUsers(client)
      setUsers(list)
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setLoadError(refusalOf(caught, () => "用户名单加载失败。"))
    } finally {
      setInitial(false)
    }
  }, [client])

  useEffect(() => {
    void load()
  }, [load])

  async function handleCreate(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault()
    const name = username.trim()
    if (name === "") {
      setFormError({ text: "请输入用户名。", detail: null })
      return
    }
    if (typedPassword.length < 8) {
      setFormError({ text: "口令至少需要 8 个字符。", detail: null })
      return
    }
    if (typedPassword !== confirmedPassword) {
      setFormError({ text: "两次输入的口令不一致。", detail: null })
      return
    }
    setCreating(true)
    setFormError(null)
    try {
      await createUser(client, { username: name, password: typedPassword, isAdmin })
      setNotice(`已创建用户 ${name}。`)
      setUsername("")
      setTypedPassword("")
      setConfirmedPassword("")
      setIsAdmin(false)
      await load()
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setFormError(
        refusalOf(caught, (reason) => {
          if (reason === "username_taken") {
            return "该用户名已存在。"
          }
          if (reason === "password_too_short") {
            return "口令至少需要 8 个字符。"
          }
          return "创建用户失败。"
        }),
      )
    } finally {
      setCreating(false)
    }
  }

  /** One account changed somewhere in the table: say so, and read the list again. */
  const userChanged = useCallback(
    (message: string): void => {
      setNotice(message)
      void load()
    },
    [load],
  )

  return (
    <section className="users-page flex flex-col gap-6">
      <PageHeader
        title="用户"
        description="平台上的每一个账号：创建账号，重置口令，停用或启用，授予或撤销管理员权限。"
      />
      {notice !== null && (
        <SuccessNotice
          action={
            <Button size="sm" variant="ghost" onClick={() => setNotice(null)}>
              知道了
            </Button>
          }
        >
          {notice}
        </SuccessNotice>
      )}
      <div className="users-layout">
        <div className="users-listing">
          {loadError !== null && (
            <AlertNotice onRetry={() => void load()}>
              <p>{loadError.text}</p>
              {loadError.detail !== null && <span className="error-detail">{loadError.detail}</span>}
            </AlertNotice>
          )}
          {initial && loadError === null && <LoadingNotice label="正在加载用户名单…" />}
          {users !== null && (
            <DataTable
              caption="用户"
              // The three short columns are only as wide as the value they hold (`w-px` on the
              // header): the room they leave goes to the name and to the row's actions.
              columns={[
                { label: "用户名" },
                { label: "管理员", className: "w-px" },
                { label: "状态", className: "w-px" },
                { label: "创建时间", className: "w-px" },
                { label: "操作" },
              ]}
            >
              {users.map((account) => (
                <UserRow key={account.user_id} user={account} onChanged={userChanged} />
              ))}
            </DataTable>
          )}
        </div>
        <Panel
          label="创建用户"
          className="user-create"
          description="账号由管理员创建，不开放自行注册。口令至少 8 个字符。"
        >
          <form className="user-create-fields" onSubmit={(event) => void handleCreate(event)}>
            <LabeledField label="用户名" className="user-create-field">
              <Input
                autoComplete="off"
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                disabled={creating}
              />
            </LabeledField>
            <LabeledField label="口令" className="user-create-field">
              <PasswordInput
                autoComplete="new-password"
                value={typedPassword}
                onChange={(event) => setTypedPassword(event.target.value)}
                disabled={creating}
              />
            </LabeledField>
            <LabeledField label="确认口令" className="user-create-field">
              <PasswordInput
                autoComplete="new-password"
                value={confirmedPassword}
                onChange={(event) => setConfirmedPassword(event.target.value)}
                disabled={creating}
              />
            </LabeledField>
            <CheckField
              label="设为管理员"
              checked={isAdmin}
              onChange={setIsAdmin}
              disabled={creating}
            />
            {formError !== null && (
              <p role="alert" className="form-error">
                {formError.text}
                {formError.detail !== null && <span className="error-detail">{formError.detail}</span>}
              </p>
            )}
            {/* The form's main action is at its foot, on the right. */}
            <FormActions>
              <Button type="submit" disabled={creating}>
                {creating ? "正在创建…" : "创建用户"}
              </Button>
            </FormActions>
          </form>
        </Panel>
      </div>
    </section>
  )
}

interface UserRowProps {
  readonly user: SignedInUser
  /** The user changed: the page says so and reads the list again. */
  readonly onChanged: (message: string) => void
}

/** The round mark a row leads with: the first letter of the user's name. */
function initialOf(username: string): string {
  return username.trim().charAt(0).toUpperCase() || "?"
}

function UserRow({ user, onChanged }: UserRowProps): ReactElement {
  const client = useGatewayClient()
  const [open, setOpen] = useState<OpenPanel>(null)
  const [sending, setSending] = useState(false)
  const [actionError, setActionError] = useState<Refusal | null>(null)
  const [newPassword, setNewPassword] = useState("")

  function toggle(panel: Exclude<OpenPanel, null>): void {
    setActionError(null)
    setNewPassword("")
    setOpen(open === panel ? null : panel)
  }

  async function send(patch: { password?: string; isActive?: boolean; isAdmin?: boolean }, message: string): Promise<void> {
    setSending(true)
    setActionError(null)
    try {
      await patchUser(client, user.user_id, patch)
      setOpen(null)
      onChanged(message)
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setActionError(
        refusalOf(caught, (reason) => {
          if (reason === "cannot_remove_own_administrator_role") {
            return "无法撤销自己的管理员权限：平台必须始终保留至少一名管理员。"
          }
          if (reason === "cannot_deactivate_own_account") {
            return "无法停用自己的账号：停用后您将无法登录，也无法恢复。如需停用，请由另一位管理员操作。"
          }
          if (reason === "password_too_short") {
            return "口令至少需要 8 个字符。"
          }
          // A refusal the page does not know: it names the action that was refused, so that the
          // user is not told it was another one.
          if ("password" in patch) {
            return "重置口令失败。"
          }
          if ("is_active" in patch) {
            return "更改用户状态失败。"
          }
          return "更改管理员权限失败。"
        }),
      )
    } finally {
      setSending(false)
    }
  }

  async function confirmReset(): Promise<void> {
    if (newPassword.length < 8) {
      setActionError({ text: "口令至少需要 8 个字符。", detail: null })
      return
    }
    await send({ password: newPassword }, `已重置 ${user.username} 的口令。`)
    setNewPassword("")
  }

  const roleButton = user.is_admin ? "撤销管理员" : "设为管理员"
  const stateButton = user.is_active ? "停用" : "启用"

  return (
    <Fragment>
      <tr>
        <td>
          <span className="user-cell">
            <span aria-hidden="true" className="user-avatar" data-initial={initialOf(user.username)} />
            <span className="user-name">{user.username}</span>
          </span>
        </td>
        <td>
          <Badge tone="outline">{user.is_admin ? "是" : "否"}</Badge>
        </td>
        <td>
          <StatusTag tone={user.is_active ? "success" : "neutral"}>{user.is_active ? "启用" : "停用"}</StatusTag>
        </td>
        <td className="user-created">{formatTimestamp(user.created_at)}</td>
        <td className="user-actions">
          <Button
            size="sm"
            variant="ghost"
            className="px-2.5"
            aria-expanded={open === "reset-password"}
            onClick={() => toggle("reset-password")}
          >
            重置口令
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="px-2.5"
            aria-expanded={open === "active"}
            onClick={() => toggle("active")}
          >
            {stateButton}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="px-2.5"
            aria-expanded={open === "admin"}
            onClick={() => toggle("admin")}
          >
            {roleButton}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="px-2.5"
            aria-expanded={open === "tokens"}
            onClick={() => toggle("tokens")}
          >
            访问令牌
          </Button>
        </td>
      </tr>
      {open !== null && (
        <tr className="user-panel-row">
          <td colSpan={5}>
            <div className="user-panel">
              {open === "reset-password" && (
                <div className="user-panel-action">
                  <p className="panel-warning">重置口令会结束该用户的所有会话，并撤销其所有访问令牌。</p>
                  <LabeledField label="新口令" className="user-panel-field">
                    <PasswordInput
                      autoComplete="new-password"
                      value={newPassword}
                      onChange={(event) => setNewPassword(event.target.value)}
                      disabled={sending}
                    />
                  </LabeledField>
                  <div className="user-panel-buttons">
                    <Button disabled={sending} onClick={() => void confirmReset()}>
                      {sending ? "正在重置…" : "确认重置"}
                    </Button>
                    <Button disabled={sending} variant="outline" onClick={() => toggle("reset-password")}>
                      取消
                    </Button>
                  </div>
                </div>
              )}
              {open === "active" &&
                (user.is_active ? (
                  <div className="user-panel-action">
                    <p className="panel-warning">停用后该用户将无法登录，其所有会话将被结束、访问令牌将被撤销。</p>
                    <div className="user-panel-buttons">
                      <Button variant="destructive"
                        disabled={sending}
                        onClick={() => void send({ isActive: false }, `已停用 ${user.username}。`)}
                      >
                        {sending ? "正在处理…" : "确认停用"}
                      </Button>
                      <Button disabled={sending} variant="outline" onClick={() => toggle("active")}>
                        取消
                      </Button>
                    </div>
                  </div>
                ) : (
                  <div className="user-panel-action">
                    <p>重新启用后，该用户即可重新登录。</p>
                    <div className="user-panel-buttons">
                      <Button
                        disabled={sending}
                        onClick={() => void send({ isActive: true }, `已启用 ${user.username}。`)}
                      >
                        {sending ? "正在处理…" : "确认启用"}
                      </Button>
                      <Button disabled={sending} variant="outline" onClick={() => toggle("active")}>
                        取消
                      </Button>
                    </div>
                  </div>
                ))}
              {open === "admin" &&
                (user.is_admin ? (
                  <div className="user-panel-action">
                    <p className="panel-warning">撤销后该用户将不再是管理员，无法再打开管理员页面。</p>
                    <div className="user-panel-buttons">
                      <Button variant="destructive"
                        disabled={sending}
                        onClick={() => void send({ isAdmin: false }, `已撤销 ${user.username} 的管理员权限。`)}
                      >
                        {sending ? "正在处理…" : "确认撤销"}
                      </Button>
                      <Button disabled={sending} variant="outline" onClick={() => toggle("admin")}>
                        取消
                      </Button>
                    </div>
                  </div>
                ) : (
                  <div className="user-panel-action">
                    <p>将授予该用户管理员权限，其将可以管理用户并查看审计记录。</p>
                    <div className="user-panel-buttons">
                      <Button
                        disabled={sending}
                        onClick={() => void send({ isAdmin: true }, `已授予 ${user.username} 管理员权限。`)}
                      >
                        {sending ? "正在处理…" : "确认授予"}
                      </Button>
                      <Button disabled={sending} variant="outline" onClick={() => toggle("admin")}>
                        取消
                      </Button>
                    </div>
                  </div>
                ))}
              {open === "tokens" && <UserTokens userId={user.user_id} />}
              {actionError !== null && (
                <AlertNotice>
                  <p>{actionError.text}</p>
                  {actionError.detail !== null && <span className="error-detail">{actionError.detail}</span>}
                </AlertNotice>
              )}
            </div>
          </td>
        </tr>
      )}
    </Fragment>
  )
}
