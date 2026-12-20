# Smog-Smart Morning

**Who it's for:** Delhi students who travel or practise early on winter smog mornings.

**Problem:** The nearest air-quality station is often hours old, and most apps hide that.

**What it does:** Ranks nearby stations by distance plus data age (`score = km + 2 x hours_old`),
shows when each station last reported, explains why it picked one, and says
"No recent data nearby" when everything is stale. A toggle switches between "Freshest" and "Closest".

**Where AWS fits**
- AWS Lambda (Python): ranking logic, exposed through a Function URL
- AWS Amplify: hosts the web page

**Limits:** Demo uses sample readings (real station names, approximate coordinates).
Not medical advice.

**Run locally:** open `web/index.html` after pasting your Lambda URL.
