import React, { useState } from 'react'
import { api } from '../api.js'
import { CONNECTED, capLabel, connectedBadge, connectedStatus, creatorLabel, fmtNum } from '../util.js'
import { Chip, Collapsible, ErrorNote, Spinner, useAction } from './Common.jsx'
import Kanban from './Kanban.jsx'
import AddTask from './AddTask.jsx'

// The model cell of a delivery agent filled by a connected agent (its row keeps the connected
// agent's id in `provider`): "its own model" and a badge such as "Jane · A2A".
export function ConnectedBadge({ agentRow, ca }) {
  const st = ca ? connectedStatus(ca) : null
  const title = ca
    ? `Connected agent ${ca.name}: ${ca.kind_label}, ${ca.direct ? `reached directly over ${ca.protocol_label}` : 'through an agent host'}. ${st.text}.`
    : `Connected agent ${agentRow.provider} (no longer in Agents & models)`
  return (
    <>
      <span className="muted">its own model</span>{' '}
      <span className="chip connected-badge" title={title}>{ca ? connectedBadge(ca) : 'removed connected agent'}</span>
      {ca && ca.availability !== 'available' && <span className={`nowrap ca-mini t-${st.tone}`}> {st.text.toLowerCase()}</span>}
    </>
  )
}

// The standing note an agent left for its team (0.5): a small chip by the name with the note
// itself in the tooltip.
function NoteChip({ note }) {
  if (!note) return null
  return <span className="chip note-chip" title={note}>note</span>
}

// The routing evidence for a delivery agent (0.5): Done / Failed / reworked task count.
function EvidenceChip({ evidence }) {
  if (!evidence) return null
  const { done, failed, reworks } = evidence
  const title = `Routing evidence: ${done} Done, ${failed} Failed, ${reworks} reworked`
  return <span className="chip evidence-chip" title={title}>{done}D{failed ? ` ${failed}F` : ''}{reworks ? ` ${reworks}R` : ''}</span>
}

function Roster({ agents, tasksById, onAgent, connectedById = {}, notesById = {}, evidenceById = {} }) {
  if (!agents.length) return <div className="muted">No agents.</div>
  return (
    <div className="table-scroll">
    <table className="table compact roster">
      <thead><tr><th>Role</th><th>Name</th><th>Model</th><th>State</th><th>Task</th><th>Tokens</th><th>Calls/Err</th><th>Record</th></tr></thead>
      <tbody>
        {agents.map((a) => (
          <tr key={a.id}>
            <td>{a.role.replace(/_/g, ' ')}</td>
            <td><button type="button" className="link" onClick={() => onAgent(a)}>{a.name}</button>{' '}<NoteChip note={notesById[a.id]} /></td>
            <td>{a.harness === CONNECTED ? <ConnectedBadge agentRow={a} ca={connectedById[a.provider]} /> : <>
              {a.model}{a.harness && a.harness !== 'daash' && (
                <> <span className="chip harness-badge" title={`harness: ${a.harness}`}>{a.harness}</span></>
              )}</>}
              {(a.capabilities || []).length > 0 && (
                <div className="caps" title={`capabilities: ${a.capabilities.map(capLabel).join(', ')}`}>
                  {a.capabilities.map((c) => <span key={c} className="chip cap-chip">{capLabel(c)}</span>)}
                </div>
              )}</td>
            <td><Chip status={a.state} /></td>
            <td className="clip">{a.current_task_id ? (tasksById[a.current_task_id]?.name || a.current_task_id) : '-'}</td>
            <td>{fmtNum(a.tokens_used)}</td>
            <td>{a.calls}/<span className={a.errors ? 'bad' : ''}>{a.errors}</span></td>
            <td><EvidenceChip evidence={evidenceById[a.id]} /></td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  )
}

function Standards({ team, onChanged }) {
  const [dor, setDor] = useState('')
  const [dod, setDod] = useState('')
  const { busy, error, run } = useAction()
  const regen = () => run(async () => { await api.generateQuality(team.id, dor, dod); onChanged() })
  return (
    <Collapsible title="Definition of Ready / Done">
      <h4>Definition of Ready (team additions)</h4>
      <p className="prewrap">{team.definition_of_ready || <span className="muted">Not generated yet.</span>}</p>
      <h4>Definition of Done (team mission level)</h4>
      <p className="prewrap">{team.definition_of_done || <span className="muted">Not generated yet.</span>}</p>
      <div className="form regen">
        <label>DoR guidance<input value={dor} onChange={(e) => setDor(e.target.value)} /></label>
        <label>DoD guidance<input value={dod} onChange={(e) => setDod(e.target.value)} /></label>
        <ErrorNote error={error} />
        <div><button className="btn small" onClick={regen} disabled={busy}>
          {busy ? <Spinner label="Quality Judgement is working (can take a while)" /> : 'Regenerate with guidance'}</button></div>
      </div>
    </Collapsible>
  )
}

export default function TeamCard({ entry, teamsById, onOpenTask, onAgent, onChanged, connectedById }) {
  const { team, agents, tasks, notes = {}, evidence = {} } = entry
  const agentsById = Object.fromEntries(agents.map((a) => [a.id, a]))
  const tasksById = Object.fromEntries(tasks.map((t) => [t.id, t]))
  return (
    <article className="card team">
      <div className="team-head">
        <h3>{team.name}</h3>
        <Chip status={team.status} />
      </div>
      <p className="mission">{team.mission_statement}</p>
      <div className="muted team-meta">
        created by {creatorLabel(team, teamsById)} · generation {team.generation}
        {team.next_focus && <> · focus: {team.next_focus}</>}
      </div>
      <Roster agents={agents} tasksById={tasksById} onAgent={onAgent} connectedById={connectedById}
              notesById={notes} evidenceById={evidence} />
      <Standards team={team} onChanged={onChanged} />
      <Kanban tasks={tasks} agentsById={agentsById} onOpen={onOpenTask} />
      <AddTask team={team} onAdded={onChanged} />
    </article>
  )
}
