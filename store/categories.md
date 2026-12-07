---
layout: default
title: Categories
description: Apps for Rustic Studio, grouped by what they help you do.
permalink: /categories/
---
<div class="sf-wrap sf-page">
  <nav class="sf-crumbs" aria-label="Breadcrumb"><a href="{{ '/apps/' | relative_url }}">Apps</a> <span aria-hidden="true">›</span> <span aria-current="page">Categories</span></nav>
  <header class="sf-page-head">
    <h1>Categories</h1>
    <p class="sf-lead">{{ site.data.storefront.categories_page.intro | escape }}</p>
  </header>
  {%- include category-tiles.html %}
</div>
