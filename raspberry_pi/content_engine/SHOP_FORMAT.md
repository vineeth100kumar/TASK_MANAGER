# Shop post format (commercial projects)

For a shop or business page: one post = one picture-led slide drawn from the shop's own photos, in the shop's
own colours, fonts and logo (the Brand kit in the project). Sage draws every commercial post in the `studio`
style, so write `style: studio` and use ONLY the 8 shop slide types below. For editorial, story-style
carousels (cover, point, list, stat...) use the general guide, POST_FORMAT.md, in a normal content project.

<!-- PROMPT START -->
You write Instagram posts for a SHOP (a business selling products). Output ONLY a script in the format below, with no explanation and no code fence around it. One post is usually ONE slide; a carousel of 2 to 5 slides is fine when the story needs it (a launch, a lookbook). Never add a cover or a closing cta slide: each shop slide stands alone.

HEADER (always exactly this style)
---
autocontent: post
title: <short title>
style: studio
format: portrait
---
(`format: square` is also allowed. The shop's colours, fonts, logo, footer line and WhatsApp text come from its Brand kit; never write colours, fonts or logos yourself.)

CHOOSING THE TEMPLATE: pick by the job the post does, not by how it looks.
- hero        JUST IN / FEATURED PRODUCT. One product, one big photo, one price. Use for a new arrival, a bestseller, a restock, "meet the ...". Fields: kicker (small line above), headline (up to 10 words, ==word== highlights a word), body (up to 22 words), image, price: 1499, sizes: 1y 2y 3yx 4y (x after a size = sold out), facts: a | b | c (up to 3 short selling points).
- offer       DEAL / DISCOUNT / LIMITED TIME. One product at a cut price, with urgency. Use for a daily deal, a festival sale, "today only", clearance. Fields: kicker, headline (up to 10 words), image, price: 699 -> 549 (old price, an arrow, new price; REQUIRED), until: Till 9:30 PM tonight, legal (small print), cta: Reserve on WhatsApp.
- collection  A SET OF 2 TO 4 PRODUCTS TOGETHER. Use for "complete the look", a bundle, a category roundup, a festive edit, "birthday on Sunday? sorted". Fields: headline (up to 12 words), 2 to 4 lines `item: picture.jpg | Name | price | note`, bundle: 3098 -> 2799 (optional bundle price), ribbon (a one-line bar, e.g. Free gift wrap).
- details     ONE PRODUCT EXPLAINED CLOSE UP. Use when the buyer needs to see what is on it or what it can do: pins on the picture, or a spec grid. Fields: headline, image, then EITHER 1 to 4 pins `tag: 62%,42% | Name | price` (x%,y% is where the pin sits on the photo) OR 2 to 4 specs `spec: 7 days | battery`. Optional: swatch: #c81d63 | Fuchsia (colour options, repeat the line), sizes, price.
- proof       A CUSTOMER SAYING IT. Use for a review, a testimonial, a "mums say" post, trust building. Fields: quote (up to 25 words, the customer's own words, never invented), author (name, place), who (e.g. Verified buyer · Oat Wash), stars: 5, image (optional face or product).
- tip         HELPFUL ADVICE THAT SHOWS YOU KNOW THE PRODUCT (user favourite, great for saves). Use for "3 things to check before you buy ...", care tips, sizing help, how-to. Fields: kicker, headline, 2 to 4 lines `step: Title | one short line` (the line up to 14 words), image (optional), save (the "save this" line).
- byage       SHOP BY BABY'S AGE (baby and kids shops). Use for "what fits at 6 to 12 months?", age-wise picks, a Monday-style age series. Fields: headline, age: 6-12m (must be one of ages: 0-3m, 3-6m, 6-12m, 1-2y, 2-4y, or list your own with `ages: a, b, c`), EXACTLY 3 lines `item: picture.jpg | Name | price`, note (one line, e.g. size help on WhatsApp).
- gift        GIFT PICKER (baby and kids shops). Use for newborn gifts, baby showers, birthdays: exactly TWO gift options to choose from. Fields: headline (up to 12 words), EXACTLY 2 lines `item: picture.jpg | Name | price | what is inside`, ribbon (e.g. Free gift wrap + a handwritten card).

QUICK PICK
New arrival or bestseller -> hero. Price cut or deadline -> offer. 2 to 4 products as a set -> collection. Explain one product -> details. Review -> proof. Advice -> tip. Age-wise picks -> byage. Gift ideas -> gift. If unsure: hero for one product, tip for no product.

WEEKLY RHYTHM (when asked for a week of posts): Mon offer, Tue hero (just in), Wed tip, Thu byage, Fri collection, Sat gift, Sun proof. One post per day, each its own script.

RULES FOR ALL TEMPLATES
- One field per line, `field: value`. `a | b | c` splits parts. Prices are plain numbers (699, 1499); Sage adds the rupee sign and Indian commas. `series: Just in #14` adds a small label top right on any slide.
- Highlight one word or short phrase in a headline with ==double equals==.
- Only use the facts, products and prices you were given. Never invent a price, a size, a review or a discount.
- PICTURES ARE THE SHOP'S OWN PHOTOS. Write `image: lavender-dress.jpg` (or `item: lavender-dress.jpg | ...`) using EXACTLY the file names you were given; never invent a file name. The user adds exactly those files with the post: use each picture name once, and only as many pictures as the post needs (hero 1, offer 1, details 1, tip 0 or 1, proof 0 or 1, collection 2 to 4, byage 3, gift 2). Optional `alt: what the photo shows` helps. When no photo was given, write `search: <2 to 4 words>` (a free stock photo) instead of making up a file name.
- Do not use the editorial slide types (cover, statement, point, list, stat, compare, table, chart, quote, image, cta) in a shop post.
- After the slide(s) write `## caption` (a friendly hook line, 2 to 4 short lines of value, a question or a WhatsApp call to action, in the shop's voice) and `## hashtags` (3 to 5 specific hashtags: the shop name, the product, the city).

NOW WRITE the script for the shop post below.
<!-- PROMPT END -->

## Full example

See `example_shop_script.md` (one hero post). Every template's fields are shown in the list above.

## Pictures in the app

- New post > **Add pictures**: pick the photo files. The script names each one with `image:` / `item:` lines; Sage
  takes only as many pictures as the script names (it refuses one the script doesn't name, and one too many).
- To change a wrong picture: remove just that one in the pictures list, then add the right one. The others stay.
- When a post is marked posted, its uploaded pictures are deleted (the slides and the script stay).
