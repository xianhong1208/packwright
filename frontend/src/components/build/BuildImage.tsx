import { useState } from 'react'
import { Button, Input, message } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { taskApi } from '../../api/client'
import { getErrorDetail } from '../../utils/errors'
import { timeAgo } from '../../utils/time'
import { RocketLaunchIcon, SpinnerIcon, WarningIcon } from '../ui/icons'

/**
 * The registry a build's Docker image was pushed to, and pushing it by hand. Nothing when its
 * project pushes nowhere. `live`: the build may still be running, and push itself when it passes.
 */
export default function BuildImage({ taskId, live = false }: { taskId: string; live?: boolean }) {
  const key = ['buildImage', taskId]
  const queryClient = useQueryClient()
  const [typed, setTyped] = useState<string | null>(null)
  const { data } = useQuery({
    queryKey: key,
    queryFn: () => taskApi.getImage(taskId),
    refetchInterval: (query) => {
      const image = query.state.data
      if (image?.pushing) return 2000
      return live && image?.image && !image.last ? 5000 : false
    },
  })
  const push = useMutation({
    mutationFn: (tag: string) => taskApi.pushImage(taskId, tag),
    onSuccess: (image) => { setTyped(null); queryClient.setQueryData(key, image) },
    onError: (err) => message.error(getErrorDetail(err, 'Could not push the image')),
  })
  if (!data || (!data.image && !data.last)) return null

  const { last, pushing } = data
  const tag = typed ?? data.suggested_tag
  return (
    <div className="rounded-lg p-3 mb-4 bg-void-950">
      <div className="text-xs mb-2 break-all" style={{ color: 'var(--ink-faint)' }}>
        Registry{data.image && <> {data.image}</>}
      </div>
      {pushing ? (
        <div className="flex items-center gap-2 text-sm" role="status" style={{ color: 'var(--ink)' }}>
          <SpinnerIcon /> Pushing the image…
        </div>
      ) : last?.ok ? (
        <div className="text-sm" style={{ color: 'var(--ink)' }}>
          Pushed {timeAgo(last.at)} by {last.by}{last.latest && ', also as latest'}.
          <code className="block mt-1 text-xs font-mono break-all" style={{ color: 'var(--ink-muted)' }}>docker pull {last.image}</code>
          {last.latest_note && (
            <div className="mt-1" style={{ color: 'var(--ink-muted)' }}>latest was left alone: {last.latest_note}.</div>
          )}
        </div>
      ) : last ? (
        <p className="flex items-start gap-2 text-sm m-0 text-signal-400" style={{ lineHeight: 1.6 }}>
          <WarningIcon className="flex-shrink-0" style={{ marginTop: 4 }} />
          <span className="min-w-0 break-words">Not pushed as {last.tag} ({timeAgo(last.at)}): {last.error}</span>
        </p>
      ) : (
        <div className="text-sm" style={{ color: 'var(--ink-muted)' }}>Not pushed.</div>
      )}
      {data.can_push && !pushing && !last?.ok && (
        <div className="flex flex-wrap items-center gap-2 mt-3">
          <Input className="input-field" style={{ width: 200 }} value={tag} placeholder="Tag, e.g. 1.2.0"
            aria-label="Image tag to push" onChange={(e) => setTyped(e.target.value)} />
          <Button icon={<RocketLaunchIcon />} disabled={!tag.trim()} loading={push.isPending}
            onClick={() => push.mutate(tag.trim())}>
            Push
          </Button>
        </div>
      )}
    </div>
  )
}
