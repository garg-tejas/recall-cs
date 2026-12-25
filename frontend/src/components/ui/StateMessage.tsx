import type { HTMLAttributes } from 'react'

import { cx } from './cx'

type StateTone = 'info' | 'warning' | 'danger'

export interface StateMessageProps extends HTMLAttributes<HTMLDivElement> {
  title?: string
  tone?: StateTone
}

export default function StateMessage({
  title,
  tone = 'info',
  className,
  children,
  ...rest
}: StateMessageProps) {
  return (
    <div className={cx('ui-state', `ui-state--${tone}`, className)} {...rest}>
      <div className="ui-state__body">
        {title ? <h4 className="ui-state__title">{title}</h4> : null}
        {children ? <p className="ui-state__text">{children}</p> : null}
      </div>
    </div>
  )
}
