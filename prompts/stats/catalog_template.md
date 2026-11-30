---
version: 1
description: Template for the generated value catalog. Rendered by scripts/build_value_catalog.py into prompts/_generated/value_catalog.md.
---
Text values are case-sensitive. Use them exactly as written here.

- Coverage: {{ matches }} matches played from {{ date_min }} to {{ date_max }}. Questions about anything later cannot be answered.
- `competition`: {% for value in competitions %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `match_year`: {{ years | join(", ") }}
- `season` labels: {% for value in seasons %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `phase`: 'powerplay' (overs 1-6), 'middle' (overs 7-15), 'death' (overs 16-20)
- `wicket_kind`: {% for value in wicket_kinds %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `toss_decision`: {% for value in toss_decisions %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `result`: {% for value in results %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `batting_hand`: {% for value in batting_hands %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `bowling_arm`: {% for value in bowling_arms %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `bowling_category`: {% for value in bowling_categories %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- `bowling_style`: {% for value in bowling_styles %}'{{ value }}'{% if not loop.last %}, {% endif %}{% endfor %}

- Style coverage: a bowling style is recorded for {{ style_coverage }}% of deliveries and a batting hand for {{ hand_coverage }}%. The rest are NULL.

Team names (`batting_team`, `bowling_team`, `team1`, `team2`, `winner`, `toss_winner`) with the years each name appears in the data. A franchise that changed its name appears under each name:

{% for team in teams -%}
- '{{ team.name }}' ({{ team.first_year }} to {{ team.last_year }}, {{ team.matches }} matches)
{% endfor %}
