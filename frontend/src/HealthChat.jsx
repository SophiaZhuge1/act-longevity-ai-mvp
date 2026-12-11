import React, { useEffect, useRef, useState } from 'react';
import { HeartPulse, Send, ShieldCheck, Sparkles, X } from 'lucide-react';
import { demoReply, chatQuestions } from './demo-chat.js';

export default function HealthChat({ dashboard, answers, open, setOpen, demo = false }) {
  const [messages, setMessages] = useState([]);
  const [message, setMessage] = useState('');
  const log = useRef(null);
  useEffect(() => { setMessages([]); setMessage(''); }, [dashboard.user_id]);
  useEffect(() => { log.current?.scrollTo({ top: log.current.scrollHeight, behavior: 'smooth' }); }, [messages, open]);
  function send(event, suggestion) {
    event?.preventDefault();
    const question = (suggestion || message).trim();
    if (!question || question.length > 600) return;
    const answer = demoReply(question, dashboard, answers, messages);
    setMessages(current => [...current, { role: 'user', text: question }, { role: 'assistant', ...answer }]);
    setMessage('');
  }
  const prompts = chatQuestions(dashboard);
  return <><button className="chat-button" type="button" onClick={() => setOpen(!open)} aria-expanded={open} aria-controls="health-chat"><Sparkles /> Ask ACT{demo ? ' · Demo' : ''}</button>{open && <aside id="health-chat" className="chat-panel health-chat" aria-label="Ask ACT wellness chat"><header><div><span><Sparkles /></span><div><strong>Ask ACT{demo && <b className="demo-badge">DEMO</b>}</strong><small>Your assessment, explained</small></div></div><button type="button" onClick={() => setOpen(false)} aria-label="Close chat"><X /></button></header>
    <div className="chat-context"><ShieldCheck size={18}/><p>Prepared replies tailored to your assessment.<small>Runs locally in your browser. No AI service, API calls or chat storage.</small></p></div>
    <div className="chat-log" ref={log} role="log" aria-live="polite"><div className="chat-intro"><HeartPulse size={27}/><h3>Let’s make your plan clearer.</h3><p>Ask about your scores, why a recommendation appeared, or a practical next step. Choose a question below or type your own.</p></div>
      {messages.map((item, index) => <div className={`chat-message ${item.role === 'assistant' ? 'bot' : 'user'}`} key={index}><small>{item.role === 'assistant' ? 'Ask ACT · Prepared reply' : 'You'}</small><p>{item.text}</p></div>)}
    </div>
    <div className="quick-prompts">{prompts.slice(0, 4).map(prompt => <button key={prompt} type="button" onClick={() => send(null, prompt)}>{prompt}</button>)}</div>
    <details className="chat-question-library"><summary>Browse more questions</summary><div className="quick-prompts">{prompts.slice(4).map(prompt => <button key={prompt} type="button" onClick={() => send(null, prompt)}>{prompt}</button>)}</div></details>
    <form onSubmit={send}><input value={message} onChange={e => setMessage(e.target.value)} maxLength={600} aria-label="Your health question" placeholder="Ask about your health plan…"/><button type="submit" aria-label="Send health question" disabled={!message.trim()}><Send size={20}/></button></form>
    <div className="chat-bottom"><small>Wellness guidance only. For an emergency in the UK, call 999.</small><button className="chat-clear" onClick={() => { setMessages([]); setMessage(''); }} type="button">Clear chat</button></div>
  </aside>}</>;
}
