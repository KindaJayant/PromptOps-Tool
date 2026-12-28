import {useState} from 'react'

const cases = [
  ['Refund pending','Billing','Billing'],
  ['Charged twice','Billing','Account'],
  ['Locked out','Account','Account'],
  ['Reset password','Account','Account'],
]

export default function Sample(){
  const [fixed,setFixed]=useState(false)
  const rows=cases.map(([input,expected,raw])=>[input,expected,fixed?expected:raw])
  const passed=rows.filter(([,a,b])=>a===b).length
  const rate=passed/rows.length
  return <main className="max-w-3xl mx-auto p-6 md:py-20">
    <p className="font-mono text-orange-400">PromptOps / Offline example</p>
    <h1 className="text-4xl my-6 font-semibold">Can we ship the new ticket router?</h1>
    <p>Production passed 4 of 4 cases. A drop over 10 percentage points blocks a normal release. Compare two saved sets of synthetic outputs.</p>
    <div className="flex gap-4 my-6">{['v2 · Original','v3 · Revised'].map((v,i)=>
      <button key={v} aria-pressed={fixed===!!i} className="cursor-pointer border rounded px-3 py-2 aria-pressed:text-orange-400" onClick={()=>setFixed(!!i)}>{v}</button>)}</div>
    <p className="font-mono mb-5">{fixed?'Classify duplicate charges and refunds as Billing. Route access issues to Account.':'Classify refund requests as Billing. Otherwise use Account.'}</p>
    <table className="w-full text-left"><thead><tr><th>Ticket</th><th>Expected</th><th>Actual</th></tr></thead>
      <tbody>{rows.map(([q,a,b])=><tr key={q} className="border-b border-white/20"><td className="py-4">{q}</td><td>{a}</td><td className={a!==b?'text-orange-400':''}>{b}{a!==b?' ×':''}</td></tr>)}</tbody></table>
    <p role="status" className="my-6 text-xl">{passed}/4 passed · {rate<0.9?'Blocked by regression':'Eligible for promotion'}</p>
    <a className="underline" href="?workspace">Open shared workspace →</a>
    <p className="mt-2 text-sm">Use fictional data only. Workspace changes are visible to other visitors.</p>
  </main>
}
