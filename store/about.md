---
layout: default
title: About
permalink: /about/
description: Who makes these apps, how they are signed, and where to report a problem.
---
{%- comment -%}
  The same page head as the other pages (h1 and lead, the lead being this
  page's description), then the words in a panel about 720px wide.
{%- endcomment -%}
<div class="sf-wrap sf-page">
<header class="sf-page-head">
  <h1>About these apps</h1>
  <p class="sf-lead">{{ page.description | escape }}</p>
</header>
<div class="sf-panel sf-prose sf-prose-panel" markdown="1">

[Rustic AI](https://rustic.ai) makes these apps for Rustic Studio, a desktop
app for macOS, Windows and Linux that runs them on your computer, with a
local AI model or a cloud one you connect.

Rustic AI signs every app when it releases a version, and Rustic Studio
checks the signature before installing it. Studio also shows you what an
app can reach, such as the web or your files, before you install it.

This site lists the newest version of each app and is rebuilt with every
release. The apps' source is public in
[rustic-ai/rustic-apps](https://github.com/rustic-ai/rustic-apps).

Something wrong with an app? [Report a problem on
GitHub](https://github.com/rustic-ai/rustic-apps/issues).

</div>
</div>
