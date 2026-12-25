import { forwardRef, useId } from 'react'
import type { TextareaHTMLAttributes } from 'react'

import { cx } from './cx'

export interface TextareaProps
  extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  label?: string
  hint?: string
}

const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(
  function Textarea(
    {
      label,
      hint,
      className,
      rows = 5,
      id,
      ...rest
    },
    ref,
  ) {
    const generatedId = useId()
    const fieldId = id ?? `textarea-${generatedId}`
    const hintId = hint ? `${fieldId}-hint` : undefined

    return (
      <label className={cx('ui-field', className)}>
        {label ? (
          <span className="ui-field__label">
            {label}
          </span>
        ) : null}
        <textarea
          ref={ref}
          id={fieldId}
          rows={rows}
          className="ui-input ui-textarea ui-input--md"
          aria-describedby={hintId}
          {...rest}
        />
        {hint ? (
          <span id={hintId} className="ui-field__hint">
            {hint}
          </span>
        ) : null}
      </label>
    )
  },
)

export default Textarea
