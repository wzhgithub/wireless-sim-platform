/**
 * The two controls that choose the words the console labels things with.
 *
 * {@link TerminologySwitcher} is the choice of vocabulary. {@link TerminologyImport} is the way
 * to bring a vocabulary of one's own as a JSON file; a file the console refuses is said so in one
 * sentence that names what was wrong with it, and the vocabulary in use does not change.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { cn } from "../../lib/utils"
import { readTextFile } from "../../pages/scenarios/controls"
import { AlertNotice, FileField, LabeledField, SelectBox } from "../../ui/kit"
import type { TerminologyRejection } from "./profiles"
import { useTerminology } from "./TerminologyProvider"

/** One sentence, in Chinese, on why a vocabulary could not be imported. */
export function importRefusalSentence(rejection: TerminologyRejection): string {
  const where = rejection.detail ?? ""
  switch (rejection.code) {
    case "not_json":
      return "这个文件不是 JSON，无法读取。请导入一份术语别名表的 JSON 文件。"
    case "not_a_profile":
      return `这不是一份术语别名表：“${where}”不符合约定。一份别名表要有 profile_id、version、name 和 aliases 四项，每一项叫法是一个列表。`
    case "blank":
      return `别名表里有一处是空的：“${where}”。名称、术语和每一项叫法都不能为空。`
    case "term_spelled_twice":
      return `术语“${where}”写了两遍。同一个术语只能保留一种写法。`
    case "user_reserved":
      return `“${where}”不能用作终端或其他事物的叫法：“用户”（User）只指登录平台的人，终端在任何术语集下都不叫用户。`
  }
}

export interface TerminologyControlProps {
  readonly className?: string
}

/** The vocabulary in use, among every vocabulary offered. */
export function TerminologySwitcher({ className }: TerminologyControlProps): ReactElement {
  const { profileId, profiles, setProfileId } = useTerminology()
  return (
    <LabeledField label="术语显示风格" className={className}>
      <SelectBox value={profileId} onChange={(event) => setProfileId(event.target.value)}>
        {profiles.map((profile) => (
          <option key={profile.profile_id} value={profile.profile_id}>
            {profile.name}
          </option>
        ))}
      </SelectBox>
    </LabeledField>
  )
}

/** The way to import a vocabulary of one's own as a JSON file. */
export function TerminologyImport({ className }: TerminologyControlProps): ReactElement {
  const { importCustomProfile } = useTerminology()
  const [refusal, setRefusal] = useState<TerminologyRejection | null>(null)
  return (
    <div className={cn("flex min-w-0 flex-col gap-3", className)}>
      <FileField
        label="导入别名表"
        accept=".json,application/json"
        onFile={(file) => {
          void readTextFile(file).then((text) => {
            const result = importCustomProfile(text)
            setRefusal(result.ok ? null : result.rejection)
          })
        }}
      />
      {refusal !== null && <AlertNotice>{importRefusalSentence(refusal)}</AlertNotice>}
    </div>
  )
}
