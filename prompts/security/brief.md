Write an executive brief, in {{ inputs.language }}, of this security audit of `{{ project.name }}`. Readers: the owners and the factory's `feature` pipeline, which will take each fix as a request.

{% if a.final_report %}
## FINAL-REPORT.md (from the security-audit skill)
{{ a.final_report | trunc(90000) }}
{% else %}
The audit produced no final report. Explain what happened from these outputs:
- advise: {{ a.advise.output | trunc(3000) }}
- plan: {{ a.plan_units.output | trunc(3000) }}
- merge: {{ a.merge.output | trunc(3000) }}
{% endif %}
{% if a.gitleaks and a.gitleaks.output %}
## gitleaks
{{ a.gitleaks.output | trunc(4000) }}
{% endif %}
{% if a.osv and a.osv.output %}
## osv-scanner
{{ a.osv.output | trunc(6000) }}
{% endif %}

Structure:
1. Verdict in three lines: overall risk, the most serious confirmed issue, coverage gaps.
2. Table: id, severity (after the second check), title, verdict (confirmed / primitive / unclear / not checked), area.
3. Fix plan: for each confirmed or unclear finding of medium severity or above, a one-paragraph request ready for the feature pipeline (what to change, where, how to test it).
4. Facts the owners must check (from the report).
5. Gaps: steps that did not run, units not reviewed, and how to close them.
Do not add findings or change verdicts: report what the skill's report says. Findings are leads from reading code, not proof.
