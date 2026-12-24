import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { BuildResult } from '../../api/types'
import BuildResultPanel from './BuildResultPanel'
import FailureReport from './FailureReport'
import { trackFor } from './stages'

const base: BuildResult = {
  preflight: [],
  artifact: null,
  verify: null,
  report_file: null,
  duration_seconds: null,
  diagnosis: [],
}

describe('BuildResultPanel', () => {
  it('renders nothing for a result that only carries a duration', () => {
    // Docker and frontend builds record just their duration on failure; the history
    // page's copy of this panel showed an empty "Build result" card for them.
    const { container } = render(<BuildResultPanel result={{ ...base, duration_seconds: 12 }} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the artifact and the verification verdict', () => {
    render(
      <BuildResultPanel
        result={{
          ...base,
          artifact: { path: '/x', size_bytes: 1, size_human: '37.8 MB', file_count: 1, sha256: 'a'.repeat(64) },
          verify: { status: 'pass', detail: 'Binary exited cleanly', exit_code: 0 },
        }}
      />,
    )
    expect(screen.getByText('37.8 MB')).toBeInTheDocument()
    expect(screen.getByText('Binary exited cleanly')).toBeInTheDocument()
    expect(screen.getByText('SHA-256')).toBeInTheDocument()
  })

  it('shows the Docker image and its size in decimal megabytes, as docker image ls does', () => {
    render(<BuildResultPanel result={{ ...base, image: { name: 'mcp_gate:1.4.0', size_bytes: 228_400_000 } }} />)
    expect(screen.getByText('mcp_gate:1.4.0')).toBeInTheDocument()
    expect(screen.getByText('228.4 MB')).toBeInTheDocument()
  })

  it('says whether the image or the binary was smoke-tested', () => {
    const { rerender } = render(
      <BuildResultPanel result={{ ...base, verify: { status: 'pass', detail: '', exit_code: null, target: 'image', container: 'mcp_gate-smoke-1a2b3c4d' } }} />,
    )
    expect(screen.getByText('Smoke test: started the Docker image as mcp_gate-smoke-1a2b3c4d (removed afterwards).')).toBeInTheDocument()
    rerender(<BuildResultPanel result={{ ...base, verify: { status: 'pass', detail: '', exit_code: 0, target: 'binary' } }} />)
    expect(screen.getByText('Smoke test: ran the binary on the build host.')).toBeInTheDocument()
  })

  it('warns when the program listened on another port than the image exposes', () => {
    render(
      <BuildResultPanel
        result={{
          ...base,
          verify: { status: 'pass', detail: '', exit_code: null },
          port_check: { listening: [4598], expected: 8000, suggested: 4598, message: 'The program listens on 4598, but the image exposes 8000.' },
        }}
      />,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('The program listens on 4598, but the image exposes 8000. Suggested port: 4598.')
  })

  it('says nothing about ports when they match', () => {
    render(<BuildResultPanel result={{ ...base, verify: { status: 'pass', detail: '', exit_code: null }, port_check: { listening: [8000], expected: 8000, suggested: null, message: '' } }} />)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('suggests a docker run that keeps the state folders', () => {
    const run = 'docker run -d --name mcp_gate -p 4598:4598 -v mcp_gate-data:/app/data mcp_gate:1.4.0'
    render(<BuildResultPanel result={{ ...base, image: { name: 'mcp_gate:1.4.0', size_bytes: null, run_command: run, user: 'app (uid 10001)' } }} />)
    expect(screen.getByText(run)).toBeInTheDocument()
    expect(screen.getByText(/runs as app \(uid 10001\)/)).toBeInTheDocument()
  })

  it('says whether the build was isolated, and why not', () => {
    const { rerender } = render(<BuildResultPanel result={{ ...base, isolation: { isolated: true, reason: null } }} />)
    expect(screen.getByText(/Isolated: ran as an account of its own/)).toBeInTheDocument()
    rerender(<BuildResultPanel result={{ ...base, isolation: { isolated: false, reason: 'BUILD_ISOLATION is off' } }} />)
    expect(screen.getByText('Not isolated.')).toBeInTheDocument()
    expect(screen.getByText(/BUILD_ISOLATION is off/)).toBeInTheDocument()
    rerender(<BuildResultPanel result={base} />)
    expect(screen.queryByText(/isolated/i)).toBeNull()
  })

  it('says how many C files came from the compile cache', () => {
    render(<BuildResultPanel result={{ ...base, verify: { status: 'pass', detail: '', exit_code: 0 }, compile_cache: { hits: 80, compiled: 1 } }} />)
    expect(screen.getByText('Compile cache: reused 80 of 81 C files.')).toBeInTheDocument()
  })
})

describe('FailureReport', () => {
  it('names the failed stage in plain words, including frontend and docker', () => {
    const { rerender } = render(<FailureReport result={{ ...base, failed_stage: 'frontend' }} />)
    expect(screen.getByText(/Frontend \(installing dependencies/)).toBeInTheDocument()
    rerender(<FailureReport result={{ ...base, failed_stage: 'docker' }} />)
    expect(screen.getByText(/Docker \(building and exporting/)).toBeInTheDocument()
  })

  it('offers the one-click fix only when the page can apply it, with its overrides', () => {
    const result = {
      ...base,
      diagnosis: [
        { problem: 'ABI mismatch', suggestion: 'Use auto-detect', evidence: '', action: { label: 'Rebuild with auto-detect', overrides: { python_version: 'auto' } } },
      ],
    }
    const { rerender } = render(<FailureReport result={result} />)
    expect(screen.queryByRole('button', { name: 'Rebuild with auto-detect' })).toBeNull()

    const apply = vi.fn()
    rerender(<FailureReport result={result} onApplyFix={apply} />)
    fireEvent.click(screen.getByRole('button', { name: 'Rebuild with auto-detect' }))
    expect(apply).toHaveBeenCalledWith({ python_version: 'auto' })
  })

  it('prefers the error lines stored with the record over the live log', () => {
    const { rerender } = render(
      <FailureReport result={{ ...base, error_lines: ['stored: boom'] }} logs={['Error: from live log']} />,
    )
    expect(screen.getByText('stored: boom')).toBeInTheDocument()
    expect(screen.queryByText('Error: from live log')).toBeNull()

    rerender(<FailureReport result={base} logs={['compiling', 'Error: from live log']} />)
    expect(screen.getByText('Error: from live log')).toBeInTheDocument()
  })
})

describe('trackFor', () => {
  const track = (on: number) =>
    ['preflight', 'compile', 'bundle', 'verify'].map((key, i) => ({
      key, label: key, state: (i < on ? 'done' : i === on ? 'on' : 'todo') as 'done' | 'on' | 'todo',
    }))
  const states = (t: { state: string }[]) => t.map((s) => s.state)

  it('leaves a running build as it is', () => {
    expect(states(trackFor(track(1), 'running'))).toEqual(['done', 'on', 'todo', 'todo'])
  })
  it('marks every stage of a passed build done, though "done" is not on the track', () => {
    expect(states(trackFor(track(-1), 'completed'))).toEqual(['done', 'done', 'done', 'done'])
  })
  it('fails a failed build at the stage it was in', () => {
    expect(states(trackFor(track(2), 'failed'))).toEqual(['done', 'done', 'failed', 'todo'])
  })
  it('falls back to the stored failed stage once the live one is gone', () => {
    expect(states(trackFor(track(-1), 'failed', 'compile'))).toEqual(['done', 'failed', 'todo', 'todo'])
  })
  it('stops a cancelled build where it was', () => {
    expect(states(trackFor(track(1), 'cancelled'))).toEqual(['done', 'stopped', 'todo', 'todo'])
  })
})
