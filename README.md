# Agent Readiness

**Can AI agents find, read and act on your website?** More buyers now ask ChatGPT, Claude or Perplexity first, and agents are starting to book and buy for them. This checks a site the way those agents meet it, scores it out of 100, and lists the fixes worth the most points. Give it your competitors too and it ranks you against them.

Python 3.9+, standard library only. No API keys.

```bash
python3 agent_readiness.py yoursite.com
python3 agent_readiness.py yoursite.com rival1.com rival2.com          # compare
python3 agent_readiness.py yoursite.com rival1.com --html report.html  # shareable report
python3 agent_readiness.py yoursite.com --json
```

Example output:
```
yoursite.com  65/100  grade D
  Access      17/25
  Readable    15/30
  Findable    25/25
  Actionable   8/20
  Fix first:
   1. Structured data about the business (+8): Add JSON-LD (Organization or LocalBusiness) ...
   2. Structured offers or FAQs (+7): Mark up services, prices and FAQs with JSON-LD ...
   3. Forms an agent can fill (+7): Label every form field ...
```

## What it checks

| Category | Points | Checks |
|---|---|---|
| **Access** | 25 | AI search and user agents allowed in robots.txt (OAI-SearchBot, ChatGPT-User, Claude-SearchBot, Claude-User, PerplexityBot, Perplexity-User, Bingbot) · homepage under 2 seconds · sitemap · llms.txt |
| **Readable** | 30 | Text readable without JavaScript · title and meta description · JSON-LD about the business · JSON-LD for offers, services or FAQs |
| **Findable** | 25 | Pricing linked or shown · prices as text · contact page · about page |
| **Actionable** | 20 | A booking or demo link · forms with labelled fields · no CAPTCHA on the first step |

Grades: A 90+, B 80+, C 70+, D 60+, F below 60.

Blocking **training** bots (GPTBot, ClaudeBot, Google-Extended, Applebot-Extended) is reported as a note and doesn't lower the score: it's a choice about training, not about being found.

## How it works
It fetches the homepage, robots.txt, llms.txt and sitemap, then follows the homepage's pricing, contact and booking links (same site only, at most three pages). It reads the raw HTML without running JavaScript, as many agents do. It identifies itself as `agent-readiness-check` and makes about eight requests per site.

## Limits
- It doesn't ask ChatGPT or Claude whether they mention you; that needs API keys and is planned as an option.
- Link detection uses words in the link path and text, so an unusual menu can be missed.
- A site that blocks unknown clients will score low. That is a real finding for agents, but check it.

## Licence
MIT. See `LICENSE`.
