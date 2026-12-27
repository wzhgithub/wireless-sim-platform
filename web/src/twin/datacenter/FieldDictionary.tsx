/**
 * The dictionary of every field of every kind of data a run leaves (feature 55): searched, filtered
 * by the kind of data, with a sample of each field, and downloadable as CSV or JSON.
 *
 * Nothing in it is written in the console. The gateway builds the dictionary by reflection from
 * the models and the trace schemas themselves each time it is asked, so a field added to a model
 * appears here with the next request. The console searches what it answered and writes it to a
 * file — with every cell a spreadsheet would read as a formula made safe first.
 *
 * Each field says what stands behind it, the glossary's Data Origin: the gateway answers it beside
 * every field, and the page names it in Chinese in a column of its own and writes it to the file.
 * A field that is not a quantity — an identifier, a digest, a unit — has nothing behind it, and
 * the column says so with a dash.
 */

import { useMemo, useState } from "react"
import type { ReactElement } from "react"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, DataTable, Input, LabeledField, Panel, SelectBox } from "../../ui/kit"
import { csvText, jsonDocument, saveTextFile } from "./exports"
import { FIELD_EXPORT_COLUMNS, fieldOriginWords, fieldRow, filterFields } from "./datacenterLogic"
import type { DataDictionaryFieldJson, DataDictionaryJson } from "./datacenterApi"

/** How many fields a page lists; a larger dictionary is counted whole and listed in part. */
const MOST_LISTED = 200

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

export interface FieldDictionaryProps {
  readonly dictionary: DataDictionaryJson | null
  readonly failure: Failure
  readonly onReload: () => void
}

/**
 * What tells one field of the dictionary from another: the data it lies in as well as its place,
 * since two kinds of data may have a field of the same name.
 */
const fieldKey = (field: DataDictionaryFieldJson): string => `${field.source_id}:${field.path}`

/** Every field of every kind of data a run leaves, as the backend's dictionary lists them. */
export function FieldDictionary({ dictionary, failure, onReload }: FieldDictionaryProps): ReactElement {
  const [query, setQuery] = useState("")
  const [sourceId, setSourceId] = useState("")
  const [sampleOf, setSampleOf] = useState<string | null>(null)

  const sources = dictionary?.sources ?? []
  const matched = useMemo(() => filterFields(dictionary?.fields ?? [], sources, query, sourceId), [dictionary, sources, query, sourceId])
  const listed = matched.slice(0, MOST_LISTED)
  const sample = dictionary?.fields.find((field) => fieldKey(field) === sampleOf) ?? null
  const titleOfSource = (id: string): string => sources.find((source) => source.source_id === id)?.title ?? id

  const download = (format: "csv" | "json"): void => {
    if (dictionary === null) {
      return
    }
    if (format === "csv") {
      saveTextFile("data-dictionary.csv", csvText([...FIELD_EXPORT_COLUMNS], dictionary.fields.map(fieldRow)), "text/csv;charset=utf-8")
      return
    }
    saveTextFile(
      "data-dictionary.json",
      jsonDocument({ format: "wsim.twin.data-dictionary", engine_capability_api: dictionary.engine_capability_api, sources: dictionary.sources, fields: dictionary.fields }),
      "application/json;charset=utf-8",
    )
  }

  return (
    <Panel
      label="字段字典"
      description="由网关从契约与轨迹 schema 自动生成：每次请求时重新读出，不随代码漂移。"
      extra={
        <>
          <Button variant="outline" size="sm" disabled={dictionary === null} onClick={() => download("csv")}>
            下载字段表 CSV
          </Button>
          <Button variant="outline" size="sm" disabled={dictionary === null} onClick={() => download("json")}>
            下载字段表 JSON
          </Button>
          <Button variant="ghost" size="sm" onClick={onReload}>
            重新读取
          </Button>
        </>
      }
    >
      {failure !== null && <ErrorNotice error={failure} headline="无法读取字段字典：" onRetry={onReload} />}
      {dictionary === null && failure === null && <LoadingNotice label="正在读取字段字典…" />}
      {dictionary !== null && (
        <>
          <div className="flex flex-wrap items-start gap-3">
            <LabeledField label="搜索字段" className="min-w-64 flex-1">
              <Input type="search" value={query} placeholder="字段的位置、类型、说明或所属数据" onChange={(event) => setQuery(event.target.value)} />
            </LabeledField>
            <LabeledField label="数据来源" className="w-64">
              <SelectBox value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
                <option value="">全部来源</option>
                {sources.map((source) => (
                  <option key={source.source_id} value={source.source_id}>
                    {source.title}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
          </div>
          <p role="status" className="text-xs leading-5 text-muted-foreground">
            {dictionary.sources.length} 类数据、共 {dictionary.fields.length} 个字段
            {matched.length !== dictionary.fields.length && `，符合 ${matched.length} 个`}
            {matched.length > listed.length && `；下面列出前 ${listed.length} 个`}
          </p>
          {listed.length === 0 ? (
            <p className="text-sm leading-6 text-muted-foreground">没有符合这些条件的字段。</p>
          ) : (
            <DataTable caption="字段字典表" bare columns={["字段", "来源", "类型", "单位", "说明", "数据来源", ""]} tableClassName="text-xs">
              {listed.map((field) => (
                <tr key={fieldKey(field)}>
                  <td className="font-mono">{field.path}</td>
                  <td>{titleOfSource(field.source_id)}</td>
                  <td className="font-mono">{field.type}</td>
                  <td>{field.unit ?? "—"}</td>
                  <td className="text-muted-foreground">{field.description === "" ? "—" : field.description}</td>
                  {/* The glossary's Data Origin: what stands behind the field and who computed it, as the gateway answers it; nothing for a field that is not a quantity. */}
                  <td>{fieldOriginWords(field.origin) ?? "—"}</td>
                  <td className="text-right">
                    <Button variant="ghost" size="sm" aria-label={`查看样例 ${field.path}（${titleOfSource(field.source_id)}）`} onClick={() => setSampleOf(fieldKey(field))}>
                      查看样例
                    </Button>
                  </td>
                </tr>
              ))}
            </DataTable>
          )}
        </>
      )}
      {sample !== null && (
        <section aria-label="字段样例" className="flex min-w-0 flex-col gap-1">
          <h3 className="text-xs leading-5 font-medium text-muted-foreground">
            {sample.path} · 来自 {titleOfSource(sample.source_id)}
          </h3>
          <pre className="max-h-64 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs leading-5 text-foreground">{jsonDocument(sample.sample)}</pre>
        </section>
      )}
    </Panel>
  )
}
