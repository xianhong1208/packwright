import { message } from 'antd'
import { taskApi } from '../../api/client'
import type { BuildRecords } from '../../api/types'
import { triggerDownload } from '../../utils/download'
import { DownloadSimpleIcon, WarningIcon } from '../ui/icons'

/** A build's SHA256SUMS, manifest and SBOM, each downloadable on its own, and
 *  what they do not cover. They outlive the build's output. */
export default function BuildRecordFiles({ records, taskId }: { records: BuildRecords; taskId: string }) {
  const download = async (name: string) => {
    try {
      triggerDownload(await taskApi.getBuildRecord(taskId, name), name)
    } catch {
      message.error(`Could not download ${name}.`)
    }
  }

  return (
    <div className="rounded-lg p-3 mb-4 bg-void-950">
      <div className="text-xs mb-2" style={{ color: 'var(--ink-faint)' }}>
        Checksums and SBOM
        {!records.error && ` — ${records.components} ${records.components === 1 ? 'component' : 'components'}`}
      </div>
      {records.files.length > 0 && (
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {records.files.map((name) => (
            <button
              key={name}
              type="button"
              className="inline-flex items-center gap-1.5 text-sm font-mono hover:text-cyber-300"
              style={{ color: 'var(--ink)' }}
              onClick={() => download(name)}
            >
              <DownloadSimpleIcon />
              {name}
            </button>
          ))}
        </div>
      )}
      {[...(records.error ? [`They could not be written: ${records.error}`] : []), ...records.notes].map((note) => (
        <p key={note} className="flex items-start gap-2 text-xs mt-2 mb-0 text-signal-400" style={{ lineHeight: 1.6 }}>
          <WarningIcon className="flex-shrink-0" style={{ marginTop: 3 }} />
          <span className="min-w-0 break-words">{note}</span>
        </p>
      ))}
    </div>
  )
}
