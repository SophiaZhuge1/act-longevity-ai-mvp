import { useEffect, useState } from 'react';
import { CheckCircle2, LockKeyhole, Sparkles } from 'lucide-react';
import { apiFetch } from './pages-api.js';

const API = import.meta.env.VITE_API_URL || '';
const SESSION_KEY = 'act-billing-report';

export function checkoutReturn() {
  return new URLSearchParams(window.location.search).get('checkout');
}

export function savedBillingReport() {
  try {
    return JSON.parse(window.sessionStorage.getItem(SESSION_KEY));
  } catch {
    return null;
  }
}

export function clearBillingReturn() {
  try { window.sessionStorage.removeItem(SESSION_KEY); } catch { /* Storage may be disabled. */ }
  const location = new URL(window.location.href);
  location.searchParams.delete('checkout');
  window.history.replaceState(null, '', location);
}

export async function privateReportRequest(path, { user_id, chat_token }, details = {}, signal) {
  const response = await apiFetch(`${API}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id, chat_token, ...details }),
    signal,
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || 'Please try again.');
    error.status = response.status;
    throw error;
  }
  return result;
}

const plans = [
  { id: 'monthly', label: 'Monthly', price: '£9.99', interval: 'month' },
  { id: 'annual', label: 'Annual', price: '£99', interval: 'year' },
];

export default function Membership({ report, status, setStatus, returning }) {
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [checked, setChecked] = useState(false);
  const [aiConsent, setAiConsent] = useState(false);
  const [answer, setAnswer] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    privateReportRequest('/api/billing/status', report, {}, controller.signal).then(setStatus).catch((err) => {
      if (err.name !== 'AbortError') setError(err.message);
    });
    return () => controller.abort();
  }, [report, setStatus]);

  async function refreshStatus() {
    setError('');
    setBusy('status');
    try {
      setStatus(await privateReportRequest('/api/billing/status', report));
      setChecked(true);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy('');
    }
  }

  async function openStripe(action) {
    setError('');
    setBusy(action);
    try {
      const endpoint = action === 'portal' ? '/api/billing/portal' : '/api/billing/checkout';
      const { url } = await privateReportRequest(endpoint, report, action === 'portal' ? {} : { plan: action });
      try {
        window.sessionStorage.setItem(SESSION_KEY, JSON.stringify({
          user_id: report.user_id, chat_token: report.chat_token,
        }));
      } catch {
        // The access code can recover the report if session storage is unavailable.
      }
      window.location.assign(url);
    } catch (err) {
      if (err.status === 409) await refreshStatus();
      setError(err.message);
      setBusy('');
    }
  }

  async function generateRecommendations() {
    setError('');
    setBusy('ai');
    try {
      const result = await privateReportRequest('/api/chat', report, {
        message: 'Based on this wellness check and my priorities, what are one or two practical steps I can take this week? Explain which results informed each suggestion.',
        ai_consent: true,
      });
      setAnswer(result.answer);
    } catch (err) {
      if (err.status === 402) {
        setAnswer('');
        await refreshStatus();
      }
      setError(err.message);
    } finally {
      setBusy('');
    }
  }

  const waiting = returning === 'complete' && status?.configured && !status.active && !checked;
  return (
    <section className="membership-panel" id="membership" aria-labelledby="membership-title">
      <header>
        <span className="card-icon">{status?.active ? <CheckCircle2 /> : <LockKeyhole />}</span>
        <div>
          <h2 id="membership-title">ACT Wellness Membership</h2>
          <p>{status?.active ? 'Your membership is active.' : 'Get personalised recommendations based on your wellness check.'}</p>
        </div>
      </header>
      {!status && !error && <p role="status">Checking your membership…</p>}
      {status?.configured === false && <p>Checkout is unavailable until Stripe test mode is configured for this staging app.</p>}
      {returning === 'cancelled' && !status?.active && <p role="status">You left checkout. Your free report is ready above.</p>}
      {waiting && <p role="status">Stripe is confirming your membership. Check again below.</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
      {status && !status.can_manage && !waiting && (
        <>
          <div className="membership-plans">
            {plans.map(({ id, label, price, interval }) => (
              <article key={id}>
                <h3>{label}</h3>
                <p><strong>{price}</strong> per {interval}</p>
                <button className="primary-button" type="button" disabled={!status.configured || !!busy} onClick={() => openStripe(id)}>
                  {busy === id ? 'Opening Stripe…' : `Choose ${label.toLowerCase()}`}
                </button>
              </article>
            ))}
          </div>
          <p>Have an early-access code? Enter it under <strong>Add promotion code</strong> in Stripe Checkout. Membership renews automatically and you can cancel in billing settings.</p>
          <p className="membership-test-note">Staging checkout uses Stripe test mode. No real payments are taken.</p>
        </>
      )}
      {status?.can_manage && (
        <button type="button" className="secondary-button" disabled={!!busy} onClick={() => openStripe('portal')}>
          {busy === 'portal' ? 'Opening Stripe…' : 'Manage subscription'}
        </button>
      )}
      {(waiting || !status) && (
        <button type="button" className="secondary-button" disabled={!!busy} onClick={refreshStatus}>
          {busy === 'status' ? 'Checking…' : 'Check membership status'}
        </button>
      )}
      {status?.active && status.premium?.ai_available && (
        <div className="membership-ai">
          <h3>Ask ACT for a personalised AI plan</h3>
          <label><input type="checkbox" checked={aiConsent} onChange={(event) => setAiConsent(event.target.checked)} />
            <span>I agree to share relevant answers, scores and my postcode area with OpenAI to generate my suggestions.</span>
          </label>
          <button type="button" className="primary-button" onClick={generateRecommendations} disabled={!aiConsent || !!busy}>
            <Sparkles size={18} /> {busy === 'ai' ? 'Preparing your plan…' : 'Generate my next steps'}
          </button>
          {answer && <p className="membership-answer" role="status">{answer}</p>}
        </div>
      )}
      {status?.active && !status.premium?.ai_available && <p>Live AI suggestions are currently unavailable. Your tailored wellness recommendations are below.</p>}
    </section>
  );
}
