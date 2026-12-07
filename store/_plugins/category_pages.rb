# A page for each category the store lists, at /categories/<slug>/, with the
# category layout. The categories come from _data/store.json, which
# `forge store export` writes before Jekyll runs, so a new category gets its
# page with no file to add. The slug is Jekyll's slugify, as the templates'
# `| slugify` filter makes it.
module RusticStore
  class CategoryPage < Jekyll::PageWithoutAFile
    def initialize(site, category)
      slug = Jekyll::Utils.slugify(category)
      super(site, site.source, File.join("categories", slug), "index.html")
      data["layout"] = "category"
      data["title"] = category
      data["category"] = category
    end
  end

  class CategoryPages < Jekyll::Generator
    safe true

    def generate(site)
      store = site.data["store"] || {}
      (store["categories"] || []).each do |category|
        site.pages << CategoryPage.new(site, category)
      end
    end
  end
end
