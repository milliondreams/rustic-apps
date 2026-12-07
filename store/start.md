---
layout: default
title: Getting started
description: Get Rustic Studio, pick an app and ask your first question.
permalink: /start/
---
{%- comment -%}
  Three steps, each a panel with its action pinned to the bottom so the
  actions share a line, then the featured apps as good first apps on the
  shared card grid. What Studio is sits in the page head, under the lead.
{%- endcomment -%}
{%- assign front = site.data.storefront -%}
{%- assign store = site.data.store -%}
<div class="sf-wrap sf-page">
  <header class="sf-page-head">
    <h1>Getting started</h1>
    <p class="sf-lead">{{ front.start.intro | escape }}</p>
    <p class="sf-studio-line">{{ front.studio_line | escape }}</p>
  </header>
  <ol class="sf-steps">
    {%- for step in front.steps %}
    <li class="sf-panel sf-step">
      <span class="sf-step-number" aria-hidden="true">{{ forloop.index }}</span>
      <span class="sf-step-title">{{ step.title | escape }}</span>
      <span class="sf-step-text">{{ step.text | escape }}</span>
      {%- if forloop.first %}
      <a class="sf-button primary small sf-step-action" href="{{ front.studio_url | escape }}" rel="noopener">Get Rustic Studio</a>
      {%- elsif forloop.index == 2 %}
      <a class="sf-step-action sf-step-link" href="{{ '/apps/' | relative_url }}">Browse the apps here first <span aria-hidden="true">→</span></a>
      {%- endif %}
    </li>
    {%- endfor %}
  </ol>

  {%- capture featured_ids -%}
  {%- for pair in site.data.apps.apps -%}{%- if pair[1].featured -%}{{ pair[1].featured | prepend: "000" | slice: -3, 3 }}:{{ pair[0] }} {% endif -%}{%- endfor -%}
  {%- endcapture -%}
  {%- assign featured_ids = featured_ids | split: " " | sort -%}
  {%- if featured_ids.size > 0 %}
  <section class="sf-section-top" aria-labelledby="first-heading">
    <h2 id="first-heading" class="sf-section-title">{{ front.start.first_apps | escape }}</h2>
    <ul class="sf-cards">
      {%- for entry in featured_ids %}
      {%- assign app_id = entry | split: ":" | last -%}
      {%- assign app = store.apps | where: "app_id", app_id | first -%}
      {%- if app %}{% include app-card.html app=app %}{% endif %}
      {%- endfor %}
    </ul>
  </section>
  {%- endif %}
</div>
