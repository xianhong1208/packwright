import { useState } from 'react'
import { Button, Input, message } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { taskApi } from '../../api/client'
import { getErrorDetail } from '../../utils/errors'
import { timeAgo } from '../../utils/time'
import { RocketLaunchIcon, SpinnerIcon, WarningIcon } from '../ui/icons'

/**
 * Where a build was published, and publishing it by hand. Nothing when its project
 * publishes nowhere. `live`: the build may still be running, and publish itself when it passes.
 */
export default function BuildRelease({ taskId, live = false }: { taskId: string; live?: boolean }) {
  const key = ['buildRelease', taskId]
  const queryClient = useQueryClient()
  const [typed, setTyped] = useState<string | null>(null)
  const { data } = useQuery({
    queryKey: key,
    queryFn: () => taskApi.getRelease(taskId),
    refetchInterval: (query) => {
      const release = query.state.data
      if (release?.publishing) return 2000
      return live && release?.repository && !release.last ? 5000 : false
    },
  })
  const publish = useMutation({
    mutationFn: (tag: string) => taskApi.publishRelease(taskId, tag),
    onSuccess: (release) => { setTyped(null); queryClient.setQueryData(key, release) },
    onError: (err) => message.error(getErrorDetail(err, 'Could not publish the build')),
  })
  if (!data || (!data.repository && !data.last)) return null

  const { last, publishing } = data
  const tag = typed ?? data.suggested_tag
  return (
    <div className="rounded-lg p-3 mb-4 bg-void-950">
      <div className="text-xs mb-2 break-all" style={{ color: 'var(--ink-faint)' }}>
        Release{data.repository && <> on {data.repository.replace(/^https?:\/\//, '')}</>}
      </div>
      {publishing ? (
        <div className="flex items-center gap-2 text-sm" role="status" style={{ color: 'var(--ink)' }}>
          <SpinnerIcon /> Uploading the files…
        </div>
      ) : last?.ok ? (
        <div className="text-sm" style={{ color: 'var(--ink)' }}>
          Published to {last.draft ? 'the draft ' : ''}
          <a href={last.url ?? undefined} target="_blank" rel="noreferrer">{last.tag}</a> {timeAgo(last.at)} by {last.by}.
          {last.draft && ' Publish the draft there to make it public.'}
        </div>
      ) : last ? (
        <p className="flex items-start gap-2 text-sm m-0 text-signal-400" style={{ lineHeight: 1.6 }}>
          <WarningIcon className="flex-shrink-0" style={{ marginTop: 4 }} />
          <span className="min-w-0 break-words">Not published to {last.tag} ({timeAgo(last.at)}): {last.error}</span>
        </p>
      ) : (
        <div className="text-sm" style={{ color: 'var(--ink-muted)' }}>Not published.</div>
      )}
      {data.can_publish && !publishing && !last?.ok && (
        <div className="flex flex-wrap items-center gap-2 mt-3">
          <Input className="input-field" style={{ width: 200 }} value={tag} placeholder="Tag, e.g. v1.2.0"
            aria-label="Tag to publish under" onChange={(e) => setTyped(e.target.value)} />
          <Button icon={<RocketLaunchIcon />} disabled={!tag.trim()} loading={publish.isPending}
            onClick={() => publish.mutate(tag.trim())}>
            Publish
          </Button>
        </div>
      )}
    </div>
  )
}
