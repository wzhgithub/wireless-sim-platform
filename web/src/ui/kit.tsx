/**
 * The console's own set of parts, in the manner of the reference pages (ADR-0014): the shapes
 * every page is made of, drawn with the tokens of `tokens.css`.
 *
 * A page takes its parts from here, so that the console keeps one look and one set of habits. The
 * parts are written in the files beside this one, each for one kind of thing:
 *
 * - `button.tsx`: a button, and the looks it comes in;
 * - `input.tsx`: a one-line field, a field for a password, and a field of several lines;
 * - `field.tsx`: a drop-down list, a control with its label, a yes-or-no, a choice among a few,
 *   and the file a person uploads;
 * - `surface.tsx`: a card, a named panel, a page's heading, the numbers a page leads with, a table
 *   of records, the fields of one record, what a form offers at its foot and a line between two
 *   things;
 * - `status.tsx`: the state of a thing in a word, and a word that sorts a thing;
 * - `notice.tsx`: a request that was refused, and a page that has nothing to list;
 * - `segmented.tsx` and `dialog.tsx`: a choice among a few set side by side, and a dialog over the
 *   page;
 * - `theme.tsx`, `tokens.ts` and `chartTheme.ts`: the scheme the page is drawn in, the tokens
 *   themselves, and what a chart is drawn with — which is the tokens' own colour.
 *
 * Each part keeps the names and roles the tests address: a panel is a named region with a heading,
 * a table is a table with column headers, a field's label names its control, and a button's name
 * is its text.
 */

import { Loader2 } from "lucide-react"
import type { ReactElement } from "react"
import type { ComponentProps } from "react"
import { Link } from "react-router-dom"
import { cn } from "../lib/utils"
import { Button, buttonVariants } from "./button"
export type { ButtonProps } from "./button"
import { Dialog } from "./dialog"
export type { DialogProps } from "./dialog"
import { CheckField, FileField, LabeledField, RadioChoice, SelectBox } from "./field"
export type {
  CheckFieldProps,
  FileFieldProps,
  LabeledFieldProps,
  RadioChoiceOption,
  RadioChoiceProps,
  SelectBoxProps,
} from "./field"
import { PasswordInput, Input, TextArea } from "./input"
export type { FieldStatus, InputProps, PasswordInputProps, TextAreaProps } from "./input"
import { SegmentedControl } from "./segmented"
export type { SegmentedControlProps, SegmentedOption } from "./segmented"
import { AlertNotice, EmptyState, NoticeFrame, SuccessNotice } from "./notice"
export type { AlertNoticeProps, EmptyStateProps } from "./notice"
import { Badge, StatusTag } from "./status"
export type { BadgeProps, StatusTagProps, Tone } from "./status"
import {
  Card,
  DataTable,
  DescriptionList,
  FormActions,
  PageHeader,
  Panel,
  Separator,
  StatCard,
  StatGrid,
} from "./surface"
export type {
  DataTableColumn,
  DataTableColumnLike,
  DataTableProps,
  DescriptionItem,
  DescriptionListProps,
  FormActionsProps,
  PageHeaderProps,
  PanelProps,
  StatCardProps,
  StatTone,
} from "./surface"

export { SuccessNotice }
export { Button, Card, CheckField, DataTable, DescriptionList, Dialog, EmptyState, FileField, FormActions, Input, LabeledField, PageHeader, Panel, PasswordInput, RadioChoice, SegmentedControl, SelectBox, Separator, StatCard, StatGrid, StatusTag, TextArea, AlertNotice, NoticeFrame, Badge, buttonVariants }

type TextLinkProps = Omit<ComponentProps<typeof Link>, "className"> & { readonly className?: string }

/** A link to another page of the console, in the size of the text around it. */
export function TextLink({ className, ...props }: TextLinkProps): ReactElement {
  return <Link className={cn("rounded-tag text-link underline-offset-4 hover:underline", className)} {...props} />
}

type TextAnchorProps = Omit<ComponentProps<"a">, "className"> & { readonly className?: string }

/** A link to a file the gateway serves: a download. */
export function TextAnchor({ className, ...props }: TextAnchorProps): ReactElement {
  return (
    <a className={cn("rounded-tag text-link underline-offset-4 hover:underline", className)} {...props} />
  )
}

/** What shows that the page is at work: a mark that turns, without a name of its own. */
export function Spinner({ className }: { readonly className?: string }): ReactElement {
  return <Loader2 aria-hidden="true" className={cn("size-4 animate-spin text-blue", className)} />
}
