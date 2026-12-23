import { Form, InputNumber } from 'antd'

/** What the console says a saved number does. */
function effect(value: number | null, siteDefault: number): string {
  const n = value ?? siteDefault
  const rule = n === 0
    ? 'Artifacts are deleted by age, however many there are.'
    : `The newest ${n === 1 ? 'artifact is' : `${n} artifacts are`} kept however old ${n === 1 ? 'it is' : 'they are'}; older ones are deleted for good.`
  return value === null ? `Site default. ${rule}` : rule
}

/** How many artifacts of its passed builds the project keeps. Empty follows the site's number. */
export default function KeepArtifacts({ value, siteDefault, disabled, onChange }: {
  value: number | null
  siteDefault: number
  disabled: boolean
  onChange: (value: number | null) => void
}) {
  return (
    <div className="glass-card p-6 mb-4">
      <h3 className="text-base font-semibold mb-4" style={{ color: 'var(--ink)' }}>Artifacts</h3>
      <Form.Item
        label={<span style={{ color: 'var(--ink-muted)' }}>Artifacts to keep</span>}
        htmlFor="keep-artifacts"
        extra={`${effect(value, siteDefault)} Logs, checksums and SBOMs always stay. Applies after the next build, or at the next cleanup.`}
        className="mb-0"
      >
        <InputNumber
          id="keep-artifacts" min={0} max={1000} precision={0} style={{ width: 160 }}
          placeholder={String(siteDefault)} value={value} disabled={disabled} onChange={onChange}
        />
      </Form.Item>
    </div>
  )
}
