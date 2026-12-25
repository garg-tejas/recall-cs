import { cx } from './cx'

export interface ProgressBarProps {
  value: number
  className?: string
  ariaLabel?: string
}

export default function ProgressBar({
  value,
  className,
  ariaLabel = 'Progress',
}: ProgressBarProps) {
  const clamped = Math.max(0, Math.min(100, value))

  return (
    <div className={cx('ui-progress', 'ui-progress--accent', className)}>
      <progress
        className="ui-progress__track"
        value={clamped}
        max={100}
        aria-label={ariaLabel}
      />
    </div>
  )
}
