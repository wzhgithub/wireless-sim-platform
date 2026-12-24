import { Fragment, useCallback, useEffect, useState } from "react"
import type { FormEvent, ReactElement } from "react"
import { Input } from "../../ui/kit"
import { GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
import { AlertNotice, Button, DataTable, LabeledField, StatusTag } from "../../ui/kit"
import { LoadingNotice } from "../../results/RequestStates"
import { formatTimestamp } from "../audit/timeFormat"
import {
  createAccessToken,
  listAccessTokens,
  refusalOf,
  revokeAccessToken,
} from "./userApi"
import type { AccessTokenRecord } from "./userApi"
import "./users.css"

/**
 * One user's access tokens: the offer that creates one (a card, with what the
 * token leads to), then the list (revoked ones included, kept for the record)
 * and the way to revoke one. A newly created token's text is shown exactly
 * once, in a box that says so and names the command line's environment
 * variable; when the box is closed the text is gone — from the page and from
 * its state. An administrator sees this below every account on the 用户 page,
 * and every user sees it for their own tokens on the 访问令牌 page.
 */

export interface UserTokensProps {
  /** The user whose tokens the panel manages. */
  readonly userId: string
}

interface TokenAction {
  readonly text: string
  readonly detail: string | null
}

export function UserTokens({ userId }: UserTokensProps): ReactElement {
  const client = useGatewayClient()
  const [tokens, setTokens] = useState<AccessTokenRecord[] | null>(null)
  const [initial, setInitial] = useState(true)
  const [loadError, setLoadError] = useState<TokenAction | null>(null)
  const [name, setName] = useState("")
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<TokenAction | null>(null)
  const [revealed, setRevealed] = useState<{ readonly value: string; readonly name: string } | null>(null)
  const [confirmId, setConfirmId] = useState<string | null>(null)
  const [revoking, setRevoking] = useState(false)
  const [revokeError, setRevokeError] = useState<TokenAction | null>(null)

  const load = useCallback(async (): Promise<void> => {
    setInitial(true)
    setLoadError(null)
    try {
      const list = await listAccessTokens(client, userId)
      setTokens(list)
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setLoadError(refusalOf(caught, () => "访问令牌加载失败。"))
    } finally {
      setInitial(false)
    }
  }, [client, userId])

  useEffect(() => {
    void load()
  }, [load])

  async function handleCreate(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault()
    const trimmed = name.trim()
    if (trimmed === "") {
      setCreateError({ text: "请输入令牌名称。", detail: null })
      return
    }
    setCreating(true)
    setCreateError(null)
    try {
      const created = await createAccessToken(client, userId, trimmed)
      setRevealed({ value: created.value, name: created.token.name })
      setName("")
      await load()
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setCreateError(refusalOf(caught, () => "创建访问令牌失败。"))
    } finally {
      setCreating(false)
    }
  }

  async function handleRevoke(tokenId: string): Promise<void> {
    setRevoking(true)
    setRevokeError(null)
    try {
      await revokeAccessToken(client, tokenId)
      setConfirmId(null)
      await load()
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setRevokeError(refusalOf(caught, () => "撤销访问令牌失败。"))
    } finally {
      setRevoking(false)
    }
  }

  return (
    <section className="user-tokens">
      {loadError !== null && (
        <AlertNotice onRetry={() => void load()}>
          <p>{loadError.text}</p>
          {loadError.detail !== null && <span className="error-detail">{loadError.detail}</span>}
        </AlertNotice>
      )}
      {initial && loadError === null && <LoadingNotice label="正在加载访问令牌…" />}
      {revealed !== null && (
        <div className="token-reveal">
          <h3>请立即复制此访问令牌</h3>
          <p>此令牌只显示这一次，关闭后将无法再次查看。</p>
          <p>请在命令行中通过环境变量 WSIM_GATEWAY_TOKEN 使用它。</p>
          <code className="token-value">{revealed.value}</code>
          <div className="user-panel-buttons">
            <Button size="sm" onClick={() => setRevealed(null)}>
              关闭
            </Button>
          </div>
        </div>
      )}
      <form className="token-create" onSubmit={(event) => void handleCreate(event)}>
        <p className="token-create-title">创建访问令牌</p>
        <p className="token-create-note">
          创建的令牌用于命令行：请在命令行中通过环境变量 WSIM_GATEWAY_TOKEN 提供令牌。
        </p>
        <div className="token-create-controls">
          <LabeledField label="令牌名称" className="token-create-field">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              disabled={creating}
            />
          </LabeledField>
          <Button type="submit" disabled={creating}>
            {creating ? "正在创建…" : "创建令牌"}
          </Button>
        </div>
        {createError !== null && (
          <p role="alert" className="form-error">
            {createError.text}
            {createError.detail !== null && <span className="error-detail">{createError.detail}</span>}
          </p>
        )}
      </form>
      <div className="user-tokens-list">
        {tokens !== null && tokens.length === 0 && <p className="user-tokens-empty">没有访问令牌。</p>}
        {tokens !== null && tokens.length > 0 && (
          <DataTable
            caption="访问令牌"
            columns={[
              { label: "名称" },
              { label: "创建时间", className: "w-44" },
              { label: "最近使用", className: "w-44" },
              { label: "状态", className: "w-24" },
              { label: "操作", className: "w-20" },
            ]}
          >
            {tokens.map((token) => {
              const confirming = confirmId === token.token_id
              return token.revoked_at === null ? (
                <Fragment key={token.token_id}>
                  <tr>
                    <td>
                      <span className="user-name">{token.name}</span>
                    </td>
                    <td className="user-created">{formatTimestamp(token.created_at)}</td>
                    <td className="user-created">
                      {token.last_used_at === null ? "从未使用" : formatTimestamp(token.last_used_at)}
                    </td>
                    <td>
                      <StatusTag tone="success">生效中</StatusTag>
                    </td>
                    <td className="user-actions">
                      <Button
                        size="sm"
                        variant="outline"
                        className="border-destructive/30 text-destructive hover:bg-destructive/10 hover:text-destructive"
                        aria-expanded={confirming}
                        onClick={() => {
                          setConfirmId(confirming ? null : token.token_id)
                          setRevokeError(null)
                        }}
                      >
                        撤销
                      </Button>
                    </td>
                  </tr>
                  {confirming && (
                    <tr className="token-confirm-row">
                      <td colSpan={5}>
                        <div className="token-confirm">
                          <p>撤销后该令牌立即失效，使用它的命令行请求将被拒绝。</p>
                          {revokeError !== null && (
                            <AlertNotice>
                              <p>{revokeError.text}</p>
                              {revokeError.detail !== null && (
                                <span className="error-detail">{revokeError.detail}</span>
                              )}
                            </AlertNotice>
                          )}
                          <div className="user-panel-buttons">
                            <Button variant="destructive"
                              disabled={revoking}
                              onClick={() => void handleRevoke(token.token_id)}
                            >
                              {revoking ? "正在撤销…" : "确认撤销"}
                            </Button>
                            <Button
                              disabled={revoking}
                              variant="outline"
                              onClick={() => {
                                setConfirmId(null)
                                setRevokeError(null)
                              }}
                            >
                              取消
                            </Button>
                          </div>
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ) : (
                <tr key={token.token_id}>
                  <td>
                    <span className="user-name">{token.name}</span>
                  </td>
                  <td className="user-created">{formatTimestamp(token.created_at)}</td>
                  <td className="user-created">
                    {token.last_used_at === null ? "从未使用" : formatTimestamp(token.last_used_at)}
                  </td>
                  <td>
                    <StatusTag tone="neutral">已撤销</StatusTag>
                  </td>
                  <td />
                </tr>
              )
            })}
          </DataTable>
        )}
      </div>
    </section>
  )
}
