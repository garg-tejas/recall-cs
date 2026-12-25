import { forwardRef, useId } from 'react'
import type { InputHTMLAttributes } from 'react'

import { cx } from './cx'

export interface InputProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size'> {
  label?: string
  hint?: string
}

const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  {
    label,
    hint,
    className,
    id,
    ...rest
  },
  ref,
) {
  const generatedId = useId()
  const fieldId = id ?? `input-${generatedId}`
  const hintId = hint ? `${fieldId}-hint` : undefined

  return (
    <label className={cx('ui-field', className)}>
      {label ? (
        <span className="ui-field__label">
          {label}
        </span>
      ) : null}
      <input
        ref={ref}
        id={fieldId}
        className="ui-input ui-input--md"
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
})

export default Input
