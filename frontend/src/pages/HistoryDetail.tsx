import { useState, useEffect } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import { Spin, Button, Tag, Tooltip, Descriptions, message, Modal } from 'antd'
import { ArrowClockwiseIcon, ArrowLeftIcon, CopyIcon, CubeIcon, DesktopIcon, DownloadSimpleIcon, HardDrivesIcon, TrashIcon, WarningCircleIcon } from '../components/ui/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { taskApi } from '../api/client'
import BuildResultPanel from '../components/build/BuildResultPanel'
import FailureReport from '../components/build/FailureReport'
import CommitChip from '../components/build/CommitChip'
import SettingOrigins from '../components/build/SettingOrigins'
import { triggerLabel } from '../utils/buildOrigin'
import type {} from '../api/types'
import { triggerUrlDownload } from '../utils/download'
import { binaryName } from '../utils/buildConfig'
import LogViewer from '../components/LogViewer'
import { STATUS_META } from '../utils/statusMeta'
import { getErrorDetail, isNotFound } from '../utils/errors'
import { PROJECT_TYPE_META } from '../utils/projectTypeMeta'
import { parseUtc, timeAgo } from '../utils/time'

export default function HistoryDetail() {
  const { taskId } = useParams<{ taskId: string }>()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [downloading, setDownloading] = useState(false)
  const [deletingWorkspace, setDeletingWorkspace] = useState(false)

  const { data: record, isLoading } = useQuery({
    queryKey: ['history', taskId],
    queryFn: () => taskApi.getHistoryItem(taskId!),
    enabled: !!taskId,
  })

  // Build log for this record. Logs live in the task manager's memory and are
  // evicted a while after completion, so older records may return none — in
  // that case the failure diagnosis (persisted in result) still carries the
  // reason. Empty logs → the log panel just isn't shown.
  const { data: logsData } = useQuery({
    queryKey: ['history-logs', taskId],
    queryFn: () => taskApi.getLogs(taskId!),
    enabled: !!taskId,
    // 404 = the log has left memory, the normal state of an older record: no retries.
    retry: (failures, err) => !isNotFound(err) && failures < 1,
  })
  const logs = logsData?.logs ?? []

  // Server-configured workspace root (GIT_WORKSPACE_DIR); empty until fetched.
  const [workspaceDir, setWorkspaceDir] = useState<string>('')
  useEffect(() => {
    taskApi.getSystemInfo().then((info) => {
      if (info.git_workspace_dir) setWorkspaceDir(info.git_workspace_dir)
    }).catch((e) => console.warn('Failed to load system info; falling back to the default value.', e))
  }, [])

  const handleDeleteWorkspace = () => {
    if (!record) return
    Modal.confirm({
      title: 'Delete this workspace?',
      icon: <WarningCircleIcon style={{ color: 'var(--color-alert-400)' }} />,
      content: (
        <div>
          <p>
            This removes the task's workspace on the server{workspaceDir ? <> (<code>{workspaceDir}/{record.task_id}</code>)</> : ''} — the cloned source and its <code>.venv</code>.
          </p>
          {record.status === 'completed' && !(record.effective?.config ?? record.config)?.docker_enabled && (
            <p className="text-orange-400">
              This is a non-Docker completed run — once deleted, its output <b>can no longer be
              downloaded</b>.
            </p>
          )}
          <p className="text-gray-400 text-sm mt-2">
            The history record is kept, so you can still find this run in History.
          </p>
        </div>
      ),
      okText: 'Delete',
      okButtonProps: { danger: true },
      cancelText: 'Cancel',
      onOk: async () => {
        setDeletingWorkspace(true)
        try {
          await taskApi.deleteTaskWorkspace(record.task_id)
          message.success('Workspace deleted.')
          queryClient.invalidateQueries({ queryKey: ['history'] })
        } catch (err: unknown) {
          const e = err as { response?: { data?: { detail?: string } } }
          message.error(e.response?.data?.detail || 'Could not delete the workspace. Please try again.')
        } finally {
          setDeletingWorkspace(false)
        }
      },
    })
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-20">
        <Spin size="large" />
      </div>
    )
  }

  if (!record) {
    return (
      <div className="text-center py-20">
        <h2 className="text-xl mb-4" style={{ color: 'var(--ink-muted)' }}>
          We couldn't find this run.
        </h2>
        <button onClick={() => navigate('/history')} className="btn-cyber">
          Back to history
        </button>
      </div>
    )
  }

  const status = STATUS_META[record.status]
  // What was built (packwright.toml's values included) is shown; a rebuild starts
  // from what was submitted, so the file is read again from the new source.
  const config = record.effective?.config ?? record.config
  const projectType = config ? PROJECT_TYPE_META[config.project_type] : null

  const formatDuration = (start: string, end: string | null): string => {
    if (!end) return '-'
    const ms = parseUtc(end).getTime() - parseUtc(start).getTime()
    if (ms < 0) return '-'
    const seconds = Math.floor(ms / 1000)
    if (seconds < 60) return `${seconds}s`
    const minutes = Math.floor(seconds / 60)
    const remainSeconds = seconds % 60
    if (minutes < 60) return `${minutes}m ${remainSeconds}s`
    const hours = Math.floor(minutes / 60)
    const remainMinutes = minutes % 60
    return `${hours}h ${remainMinutes}m`
  }

  const copyToClipboard = (text: string) => {
    navigator.clipboard.writeText(text)
    message.success('Copied to clipboard.')
  }

  return (
    <div>
      {/* Run header — status glyph + run title + a muted meta line, GitHub-Actions style. */}
      {/* On a phone the actions take their own row: beside the title they squeezed the meta line to one word per line. */}
      <div className="flex flex-wrap sm:flex-nowrap items-start gap-3 mb-6">
        <button
          onClick={() => navigate('/history')}
          aria-label="Back to history"
          className="p-2 rounded-lg mt-0.5 transition-colors"
          style={{ color: 'var(--ink-muted)' }}
        >
          <ArrowLeftIcon className="text-lg" />
        </button>

        <span
          className="mt-0.5 flex-shrink-0"
          style={{ color: status.color, fontSize: 22, display: 'inline-flex' }}
        >
          {status.icon}
        </span>

        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-3 flex-wrap">
            <h1
              className="text-xl font-semibold"
              style={{ color: 'var(--ink)', fontFamily: 'var(--font-display)' }}
            >
              {record.project_id ? <Link to={`/projects/${record.project_id}`} className="hover:underline">{record.project_name}</Link> : record.project_name}
            </h1>
            {config?.version && <span className="version-chip">{config.version}</span>}
            <span
              className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium"
              style={{ backgroundColor: status.bgColor, color: status.color }}
            >
              {status.label}
            </span>
          </div>

          <div
            className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm mt-1"
            style={{ color: 'var(--ink-faint)' }}
          >
            {projectType && <span>{projectType.label}</span>}
            {config?.docker_enabled && (
              <>
                <span aria-hidden>·</span>
                <span>Docker</span>
              </>
            )}
            <span aria-hidden>·</span>
            <span>Triggered by {record.user_name} ({triggerLabel(record.trigger)})</span>
            {record.commit_sha && (
              <>
                <span aria-hidden>·</span>
                <CommitChip sha={record.commit_sha} />
              </>
            )}
            <span aria-hidden>·</span>
            <span>Started {timeAgo(record.start_time)}</span>
            <span aria-hidden>·</span>
            <span className="font-mono">{formatDuration(record.start_time, record.end_time)}</span>
            <Tooltip title="Copy full ID">
              <span
                className="font-mono ml-1 cursor-pointer hover:text-cyber-300 inline-flex items-center gap-1"
                onClick={() => copyToClipboard(record.task_id)}
              >
                #{record.task_id.slice(0, 8)}
                <CopyIcon />
              </span>
            </Tooltip>
          </div>
        </div>

        {/* Primary actions */}
        <div className="flex flex-wrap items-center gap-2 flex-shrink-0 w-full sm:w-auto">
          {config && (
            <Button
              icon={<ArrowClockwiseIcon />}
              onClick={() =>
                navigate('/create', {
                  state: {
                    rebuild: true,
                    projectName: record.project_name,
                    config: record.config,
                  },
                })
              }
            >
              Rebuild
            </Button>
          )}
          {record.status === 'completed' && (
            <Button
              type="primary"
              icon={<DownloadSimpleIcon />}
              loading={downloading}
              onClick={async () => {
                setDownloading(true)
                try {
                  triggerUrlDownload(await taskApi.getOutputDownloadUrl(record.task_id))
                  message.success('Download started.')
                } catch (err: unknown) {
                  message.error(getErrorDetail(err, 'Could not download the output. Please try again.'))
                } finally {
                  setDownloading(false)
                }
              }}
            >
              Download output
            </Button>
          )}
          {config?.source_type === 'git' &&
            record.status !== 'running' &&
            record.status !== 'pending' && (
              <Button
                danger
                icon={<TrashIcon />}
                loading={deletingWorkspace}
                onClick={handleDeleteWorkspace}
              >
                Delete workspace
              </Button>
            )}
        </div>
      </div>

      {/* Failure diagnosis — persisted in the result, so it shows even for old
          records whose logs were already evicted. */}
      {record.status === 'failed' && (
        <FailureReport
          result={record.result}
          logs={logs}
          logHint="the full log below"
          onApplyFix={
            record.config
              ? (overrides) =>
                  navigate('/create', {
                    state: { rebuild: true, projectName: record.project_name, config: { ...record.config, ...overrides } },
                  })
              : undefined
          }
        />
      )}

      <BuildResultPanel result={record.result} taskId={record.task_id} />

      {/* Full build log (when still available in memory) — the focus. */}
      {logs.length > 0 && (
        <div className="mb-6">
          <LogViewer logs={logs} title="Build log" height={360} />
        </div>
      )}

      {/* Every setting and where it came from: packwright.toml, this build, the project, detection. */}
      {record.config && <SettingOrigins effective={record.effective} config={record.config} />}

      {/* Run details + build configuration (secondary panel) */}
      <div className="glass-card p-5">
        {/* Run details */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-x-6 gap-y-3 text-sm mb-5">
          <div>
            <div className="text-xs mb-0.5" style={{ color: 'var(--ink-faint)' }}>
              Started
            </div>
            <div style={{ color: 'var(--ink)' }}>
              {parseUtc(record.start_time).toLocaleString()}
            </div>
          </div>
          <div>
            <div className="text-xs mb-0.5" style={{ color: 'var(--ink-faint)' }}>
              Finished
            </div>
            <div style={{ color: 'var(--ink)' }}>
              {record.end_time ? parseUtc(record.end_time).toLocaleString() : '-'}
            </div>
          </div>
          <div>
            <div className="text-xs mb-0.5" style={{ color: 'var(--ink-faint)' }}>
              Duration
            </div>
            <div className="font-mono text-[var(--ink)]">
              {formatDuration(record.start_time, record.end_time)}
            </div>
          </div>
          {record.output_dir && (
            <div className="min-w-0">
              <div className="text-xs mb-0.5" style={{ color: 'var(--ink-faint)' }}>
                Output path
              </div>
              <Tooltip title={record.output_dir}>
                <div
                  className="font-mono text-xs truncate cursor-pointer"
                  style={{ color: 'var(--ink)' }}
                  onClick={() => copyToClipboard(record.output_dir)}
                >
                  {record.output_dir}
                </div>
              </Tooltip>
            </div>
          )}
        </div>

        <div className="border-t pt-5" style={{ borderColor: 'var(--seam)' }}>
          <h3
            className="text-sm font-medium mb-4"
            style={{ color: 'var(--ink-muted)' }}
          >
            Build configuration
          </h3>

          {config ? (
            <div className="space-y-4">
              {/* Type Tags */}
              <div className="flex items-center gap-3 flex-wrap">
                {projectType && (
                  <Tag icon={projectType.icon} color={projectType.tag} style={{ fontSize: 14, padding: '2px 10px' }}>
                    {projectType.label}
                  </Tag>
                )}
                {config.docker_enabled && (
                  <Tag icon={<CubeIcon />} color="#2496ED" style={{ fontSize: 14, padding: '2px 10px' }}>
                    Docker
                  </Tag>
                )}
                {/* Nuitka settings mean nothing for a frontend-only build. */}
                {config.project_type !== 'frontend_only' && (
                  <Tag style={{ fontSize: 14, padding: '2px 10px' }}>
                    Pack: {config.pack_mode === 'full' ? 'Full' : 'External'}
                  </Tag>
                )}
                {config.project_type !== 'frontend_only' && config.onefile && (
                  <Tag color="default" style={{ fontSize: 14, padding: '2px 10px' }}>
                    One-file
                  </Tag>
                )}
              </div>

              {/* Common Settings */}
              <Descriptions
                column={2}
                size="small"
                labelStyle={{ color: 'var(--ink-faint)', fontSize: 13 }}
                contentStyle={{ color: 'var(--ink)', fontSize: 13 }}
              >
                {config.source_type === 'git' ? (
                  <>
                    <Descriptions.Item label="Source" span={2}>
                      <span>Git URL</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="Git URL" span={2}>
                      <code style={{ fontSize: 12 }} className="text-[var(--ink)]">{config.git_url}</code>
                    </Descriptions.Item>
                    <Descriptions.Item
                      label={config.git_ref_type === 'tag' ? 'Tag' : 'Branch'}
                      span={2}
                    >
                      <code style={{ fontSize: 12 }}>{config.git_ref}</code>
                    </Descriptions.Item>
                    <Descriptions.Item label="Commit" span={2}>
                      {record.commit_sha ? (
                        <code style={{ fontSize: 12, overflowWrap: 'anywhere' }}>{record.commit_sha}</code>
                      ) : (
                        <span style={{ color: 'var(--ink-faint)' }}>Not recorded</span>
                      )}
                    </Descriptions.Item>
                    <Descriptions.Item label="Workspace" span={2}>
                      <code style={{ fontSize: 11, color: 'var(--ink-faint)' }}>
                        {workspaceDir ? `${workspaceDir}/${record.task_id}` : record.task_id}
                      </code>
                    </Descriptions.Item>
                  </>
                ) : (
                  <Descriptions.Item label="Project path" span={2}>
                    <code style={{ fontSize: 12 }} className="text-[var(--ink)]">{config.project_path}</code>
                  </Descriptions.Item>
                )}
                <Descriptions.Item label="Output dir">
                  <code style={{ fontSize: 12 }}>{config.output_dir}</code>
                </Descriptions.Item>
              </Descriptions>

              {/* Backend Settings */}
              {(config.project_type === 'backend_only' || config.project_type === 'fullstack') && (
                <div className="border-t pt-3" style={{ borderColor: 'var(--seam)' }}>
                  <h4 className="text-sm font-semibold text-[var(--ink-muted)] mb-3">
                    <HardDrivesIcon className="mr-1" /> Backend
                  </h4>
                  <Descriptions
                    column={2}
                    size="small"
                    labelStyle={{ color: 'var(--ink-faint)', fontSize: 13 }}
                    contentStyle={{ color: 'var(--ink)', fontSize: 13 }}
                  >
                    <Descriptions.Item label="Python version">{config.python_version === 'auto' ? 'Auto-detect' : config.python_version}</Descriptions.Item>
                    <Descriptions.Item label="Entry point">
                      <code style={{ fontSize: 12 }}>{config.entry_point}</code>
                    </Descriptions.Item>
                    <Descriptions.Item label="Binary name">
                      <code style={{ fontSize: 12 }}>{binaryName(config)}</code>
                    </Descriptions.Item>
                    <Descriptions.Item label="CPU jobs">
                      {config.nuitka_jobs > 0 ? `${config.nuitka_jobs} cores` : 'Auto'}
                    </Descriptions.Item>
                    {config.include_packages && (
                      <Descriptions.Item label="Included packages" span={2}>
                        <code style={{ fontSize: 12 }}>{config.include_packages}</code>
                      </Descriptions.Item>
                    )}
                    {config.extra_dirs && (
                      <Descriptions.Item label="Bundled source" span={2}>
                        <code style={{ fontSize: 12 }}>{config.extra_dirs}</code>
                      </Descriptions.Item>
                    )}
                    {config.data_dirs && (
                      <Descriptions.Item label="Data dirs" span={2}>
                        <code style={{ fontSize: 12 }}>{config.data_dirs}</code>
                      </Descriptions.Item>
                    )}
                  </Descriptions>
                </div>
              )}

              {/* Frontend Settings */}
              {(config.project_type === 'frontend_only' || config.project_type === 'fullstack') && (
                <div className="border-t pt-3" style={{ borderColor: 'var(--seam)' }}>
                  <h4 className="text-xs font-medium text-matrix-500 mb-3">
                    <DesktopIcon className="mr-1" /> Frontend
                  </h4>
                  <Descriptions
                    column={2}
                    size="small"
                    labelStyle={{ color: 'var(--ink-faint)', fontSize: 13 }}
                    contentStyle={{ color: 'var(--ink)', fontSize: 13 }}
                  >
                    <Descriptions.Item label="Frontend dir">
                      <code style={{ fontSize: 12 }}>{config.frontend_dir}</code>
                    </Descriptions.Item>
                    <Descriptions.Item label="Build tool">{config.frontend_build_tool}</Descriptions.Item>
                    <Descriptions.Item label="Build command">
                      <code style={{ fontSize: 12 }}>{config.frontend_build_command}</code>
                    </Descriptions.Item>
                    <Descriptions.Item label="Output dir">
                      <code style={{ fontSize: 12 }}>{config.frontend_output_dir}</code>
                    </Descriptions.Item>
                    {config.frontend_env_content && (
                      <Descriptions.Item label="Env file">
                        <code style={{ fontSize: 12 }}>{config.frontend_env_filename}</code>
                      </Descriptions.Item>
                    )}
                  </Descriptions>
                  {config.frontend_env_content && (
                    <div className="mt-3">
                      <span className="text-xs" style={{ color: 'var(--ink-faint)' }}>
                        Frontend build env
                      </span>
                      <pre
                        className="mt-1 p-3 rounded-lg text-xs overflow-auto max-h-40 bg-void-950"
                        style={{ color: 'var(--ink-muted)', border: '1px solid var(--seam)' }}
                      >
                        {config.frontend_env_content}
                      </pre>
                    </div>
                  )}
                </div>
              )}

              {/* Docker Settings */}
              {config.docker_enabled && (
                <div className="border-t pt-3" style={{ borderColor: 'var(--seam)' }}>
                  <h4
                    className="text-xs font-medium mb-3"
                    style={{ color: 'var(--color-cyber-500)' }}
                  >
                    <CubeIcon className="mr-1" /> Docker
                  </h4>
                  <Descriptions
                    column={2}
                    size="small"
                    labelStyle={{ color: 'var(--ink-faint)', fontSize: 13 }}
                    contentStyle={{ color: 'var(--ink)', fontSize: 13 }}
                  >
                    {config.docker_image_name && (
                      <Descriptions.Item label="Image name">
                        <code style={{ fontSize: 12 }}>{config.docker_image_name}</code>
                      </Descriptions.Item>
                    )}
                    <Descriptions.Item label="Base image">
                      <code style={{ fontSize: 12 }}>{config.docker_base_image}</code>
                    </Descriptions.Item>
                    <Descriptions.Item label="Exposed port">{config.docker_expose_port}</Descriptions.Item>
                    {config.project_type !== 'frontend_only' && (
                      <Descriptions.Item label="Volumes">
                        <code style={{ fontSize: 12 }}>{config.docker_volumes || '—'}</code>
                      </Descriptions.Item>
                    )}
                    {config.project_type !== 'frontend_only' && (
                      <Descriptions.Item label="Runs as">{config.docker_run_as_root ? 'root' : 'app (uid 10001)'}</Descriptions.Item>
                    )}
                    {config.docker_install_node && (
                      <Descriptions.Item label="Node.js">Installed</Descriptions.Item>
                    )}
                    {config.docker_api_proxy && (
                      <Descriptions.Item label="API proxy" span={2}>
                        <code style={{ fontSize: 12 }}>{config.docker_api_proxy}</code>
                      </Descriptions.Item>
                    )}
                  </Descriptions>
                  {config.docker_env_vars && (
                    <div className="mt-3">
                      <span className="text-xs" style={{ color: 'var(--ink-faint)' }}>
                        Docker runtime env
                      </span>
                      <pre
                        className="mt-1 p-3 rounded-lg text-xs overflow-auto max-h-40 bg-void-950"
                        style={{ color: 'var(--ink-muted)', border: '1px solid var(--seam)' }}
                      >
                        {config.docker_env_vars}
                      </pre>
                    </div>
                  )}
                  {config.docker_custom_commands && (
                    <div className="mt-3">
                      <span className="text-xs" style={{ color: 'var(--ink-faint)' }}>
                        Custom commands
                      </span>
                      <pre
                        className="mt-1 p-3 rounded-lg text-xs overflow-auto max-h-40 bg-void-950"
                        style={{ color: 'var(--ink-muted)', border: '1px solid var(--seam)' }}
                      >
                        {config.docker_custom_commands}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : (
            <p className="text-sm" style={{ color: 'var(--ink-faint)' }}>
              No configuration data available for this build.
            </p>
          )}
        </div>
      </div>
    </div>
  )
}
