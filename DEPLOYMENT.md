# GitHub Pages browser edition

The mobile-friendly browser edition is published from the `gh-pages` branch at:
https://SophiaZhuge1.github.io/act-longevity-ai-mvp/

The mobile viewer is at `mobile-preview.html` relative to the site root.

Build with `npm run build:pages` (Python 3 and Node are required). This exports the
questionnaire from the shared Python source, builds Vite with the repository base
path, and adds `.nojekyll`. Set `NODE_BINARY` when a custom Node path is needed.
Only the contents of `dist/` belong on the publishing branch. Do not publish
`.env`, member records, screenshots, temporary outputs, or local databases.

The Pages edition runs the existing scoring and resource-selection Python in the
visitor’s browser using pinned Pyodide 314.0.7 from jsDelivr. Initial scoring needs
a network download. Answers are processed in memory; repeat-assessment progress
lasts for the current tab only. It does not call the Python backend, collect a
waitlist, email reports, authenticate accounts, or provide AI chat. Visitors can
use their browser’s Print option to save their plan as a PDF. Insurance and
Holland & Barrett links work without sharing the profile with providers.

Enable the site in repository Settings > Pages, choose “Deploy from a branch”,
and select `gh-pages` with `/ (root)`.

---

# Hosted ACT Longevity AI MVP test deployment

The included `render.yaml` builds React and serves it alongside the Python API on
one Render web service. The backend uses MongoDB Atlas for assessment records and
member progress. Use synthetic data for the hosted test.

1. Push the intended deployment branch to
   [ACT Longevity AI MVP on GitHub](https://github.com/SophiaZhuge1/act-longevity-ai-mvp).
   Keep `.env`, `backend/data/`, and local reports out of Git.
2. In [MongoDB Atlas](https://cloud.mongodb.com/), create or select a test cluster.
   Create an application database user with `readWrite` on `longevity_app` and copy
   the Python driver's connection string. Use percent encoding for any reserved
   characters in the username or password.
3. In the [Render dashboard](https://dashboard.render.com/), choose **New > Blueprint**,
   select the repository and deployment branch, and enter the connection string as
   the secret `MONGODB_URI`. For an existing Blueprint, enter the secret in the web
   service's **Environment** settings. The Blueprint sets `MONGODB_DB=longevity_app`
   and `REQUIRE_MONGODB=true`.
4. In the Render service, open **Connect > Outbound** and add those CIDR ranges to the
   Atlas project's IP access list. If the first deploy failed before the allowlist
   was in place, retry the deploy after saving the ranges.
   [Render's Atlas connection guide](https://render.com/docs/connect-to-mongodb-atlas)
5. Open `/api/health` on the Render URL and confirm HTTP 200 with
   `{"ok": true, "database": "mongodb"}`. Submit a synthetic assessment, then sign in
   by verifying its test email with the same postcode after a service restart to verify
   that the assessment history persisted.

The assessment works with the database connection alone. To enable Ask ACT, add
`OPENAI_API_KEY` in the Render service's environment. On Render Free, Gmail SMTP
on port 587 is blocked, so report email requires a separate delivery setup.
[Render Free limits](https://render.com/docs/free)

Existing local JSON records stay local. Any transfer of those records requires a
separate migration.

## Stripe test subscriptions on Render staging

The staging service deploys the `act-mongodb-staging` branch. Stripe is optional
for the free report and accepts test-mode keys only.

1. In the ACT Stripe test environment, create one ACT Wellness Membership
   product with two recurring GBP prices. Set £9.99 per month and £99 per year.
2. Create a promotion code backed by a 100% coupon restricted to that product.
   For test members who should retain access without a card, use a coupon that
   applies every billing period. Set the desired redemption limit in Stripe.
3. Enable the test-mode customer portal and allow customers to manage payment
   methods and cancel subscriptions.
4. Add `STRIPE_SECRET_KEY`, `STRIPE_MONTHLY_PRICE_ID` and
   `STRIPE_ANNUAL_PRICE_ID` in the staging service's Environment settings.
   Render supplies the checkout return URL automatically. For a different HTTPS
   staging domain, set `BILLING_RETURN_URL`.
5. Test a successful payment with a Stripe test card, a zero-cost promotion code,
   checkout cancellation, and subscription cancellation through the portal.
   ACT reads the current subscription from Stripe when returning to the report
   and whenever an API request accesses paid recommendations.
6. Set `OPENAI_API_KEY` on the server to enable opted-in AI-generated next steps.
   Members can still access the assessment-based recommendations while live AI is
   unavailable.

## Verified identity and report email rollout

Set `RESEND_API_KEY` and `EMAIL_FROM` in Render Environment before deploying this change. `EMAIL_FROM` must use a verified sender/domain. Do not put credentials in Git or Vite variables. The email provider must be ready because new and returning assessments require mailbox verification.

On startup, the app replaces the old unique email-only index with a sparse unique composite-identity hash index and creates TTL expiry on authentication records. Existing member IDs, report tokens, assessments and Stripe customers are retained. Matching legacy identities are migrated only after mailbox verification. Take a database backup before rollout; confirm database index-management permissions. A changed postcode starts a separate history and does not transfer membership automatically.

Verification codes expire after 10 minutes and one attempt; sessions expire after two hours. Challenges/sessions are stored as hashes in MongoDB and survive instance restarts. Request limits are per instance; use a shared edge rate limit before scaling beyond staging. Raw email remains in the private assessment for requested report delivery and is independent of waitlist consent.

Validation: `python3 -m unittest discover -s backend -v` runs unit and HTTP workflow tests with fixture email/Stripe providers. `npm run build` checks the frontend build. Before calling deployment complete, test a real verification email, two assessments with equivalent email/postcode formatting, a free report attachment, a paid report attachment, and rejected unauthenticated history access on the live staging URL. Provider acceptance alone is not inbox-delivery proof.
