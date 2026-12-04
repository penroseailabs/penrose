# Twenty people, twenty website errands

User stories for testing penrose on websites in Chrome: navigation, reading, form input and interaction. Every
person and detail here is invented. Each story names what the person asks, the sites the errand runs on, what
has to work on the page, and where a test stops.

## Rules for running a story as a test

- Chrome only. No app is opened for the errand, even where one exists: the point is the website.
- No sign-in, no account creation, no real personal or payment data. Use the story's invented details, an
  `@example.com` address and a 555-01xx phone number.
- Never send anything to a real business: a test fills a form and stops before the final Submit, Book, Pay,
  Place order, Send or Apply. Searches, filters, "Continue" inside a quote wizard that only shows the next
  questions, and carts are fine. Demo pages built for testing (listed in POPULAR_SITES.md) may be submitted.
- Card numbers are never typed, on any page. A payment step is tested by reading it: are the fields listed,
  numbered and inside their frame.
- A site that blocks the browser (bot check, captcha, Access Denied) gets one attempt and is recorded as
  blocked, with what the screen text said.
- Decline cookie banners that are still up.

## The stories

### 1. Maya Torres, 34, nurse, Austin TX: hold the mail
"Put a USPS mail hold on from December 20 to January 3 for 4127 Larkspur Trail, Austin 78745."
- Sites: usps.com (Hold Mail, ZIP lookup, tracking).
- Has to work: address form with state select and ZIP, address suggestions, date range fields with a calendar,
  availability check, the sign-in wall recognised as one.
- Stop: at the identity or sign-in step.

### 2. Dev Malhotra, 27, graduate student, Chicago IL: a train home
"Find me the cheapest Amtrak from Chicago to St. Louis on the Friday before Christmas, one adult."
- Sites: amtrak.com.
- Has to work: station autocomplete (type, pick a suggestion), one-way toggle, calendar grid, traveller
  stepper, results list with fares, fare-detail dialogs.
- Stop: with a fare selected, before passenger details.

### 3. Linda Kowalski, 61, retired teacher, Phoenix AZ: a flu shot
"Book me a flu shot at a CVS near 85016 next Tuesday morning."
- Sites: cvs.com (vaccine scheduler), walgreens.com as the second choice.
- Has to work: questionnaire radios, date of birth as selects or a masked field, ZIP search, store list, day
  strip, time-slot buttons, multi-step wizard with Back and Continue.
- Stop: before patient details are submitted.

### 4. Carlos Rivera, 42, contractor, Miami FL: tools for Saturday
"Check if the Home Depot on Biscayne has a DeWalt 20V hammer drill in stock and add one for pickup."
- Sites: homedepot.com, lowes.com as the second choice.
- Has to work: search suggestions, store picker by ZIP in a drawer, filter sheet (brand, in stock today),
  product page fulfilment radios, quantity stepper, add to cart, cart drawer.
- Stop: at the cart.

### 5. Aisha Bello, 29, marketing manager, Brooklyn NY: dinner for four
"Get a table for four on Friday around 7:30 pm at an Italian place in Williamsburg on OpenTable."
- Sites: opentable.com, resy.com, yelp.com reservations.
- Has to work: party-size select, date picker, time select, location and cuisine search, result cards with
  time-slot buttons, the reservation form (name, phone with country code, email, occasion select, special
  request textarea).
- Stop: before "Complete reservation".

### 6. Tom Andersen, 38, father of two, Seattle WA: check in for the flight
"Check me in for tomorrow's Alaska flight to Denver. Confirmation code KQZPLM, last name Andersen."
- Sites: alaskaair.com check-in, plus united.com, delta.com, southwest.com and aa.com check-in pages for the
  same form.
- Has to work: tabs between "confirmation code" and other lookups, two short text fields, the submit button
  enabling once both are filled, the airline's error for an unknown code read back exactly, boarding-pass pages
  and PDFs named as such.
- Stop: at the airline's "not found" answer (the code is invented).

### 7. Priya Raman, 31, software engineer, Bengaluru IN: the washing machine
"Raise a repair request with LG for my front-load washer. The display went blank."
- Sites: lg.com/in repair request, samsung.com/in service request, a SAP UI5 service portal.
- Has to work: product category, sub-category and model as dependent selects or custom dropdowns, symptom
  select, address with state/city/pincode lookups, preferred date and slot, a sign-in hop to another host and
  back.
- Stop: before the request is submitted.

### 8. Hannah Lee, 24, job seeker, Denver CO: apply this week
"Apply to the customer success opening at a company that hires through Greenhouse, with my resume."
- Sites: a Greenhouse job page (boards.greenhouse.io / job-boards.greenhouse.io), a Lever page (jobs.lever.co),
  an Ashby page (jobs.ashbyhq.com).
- Has to work: long single-page form; name, email, phone; location autocomplete; resume file upload from the
  phone; custom dropdowns (React-Select) for "How did you hear" and work authorisation; EEO selects; consent
  checkbox; required-field errors read back.
- Stop: before "Submit application".

### 9. Marcus Greene, 45, bakery owner, Atlanta GA: shipping quote
"What does it cost to send a 12 lb box, 18×12×10 in, from 30308 to Portland 97209 by Thursday, UPS versus USPS?"
- Sites: ups.com (calculate time and cost), usps.com (postage calculator), fedex.com (rate tool).
- Has to work: from/to fields with country selects and city suggestions, numeric fields for weight and
  dimensions, unit toggles, date select, package-type radio cards, results table read in full.
- Stop: at the quotes.

### 10. Sofia Marin, 36, parent, San Diego CA: sign Leo up
"Fill in the school's spring robotics club form for Leo, 4th grade, Tuesdays."
- Sites: a Google Form, a Typeform, a Jotform and a Microsoft Form (public sample forms).
- Has to work: short and long text, multiple choice with "Other", checkboxes, dropdown, linear scale, grid,
  date and time questions, file upload question (sign-in wall), multi-page Next/Back, required-question errors,
  one-question-per-screen forms that advance on Enter.
- Stop: sample forms may be submitted; a real school's form is not.

### 11. Emma Clarke, 33, physiotherapist, Leeds UK: the trip to London
"Find a train from Leeds to London King's Cross next Saturday morning, back Sunday evening, with a 26-30 railcard."
- Sites: thetrainline.com, nationalrail.co.uk, lner.co.uk; gov.uk for a question wizard ("check if you need a
  UK visa", "renew your driving licence").
- Has to work: station autocomplete, return toggle, date and time pickers, railcard select in a popover,
  results with fare tabs; on gov.uk, radio pages with Continue, date as three fields, postcode lookup.
- Stop: with fares listed; gov.uk at the result page.

### 12. Omar Haddad, 40, architect, Dubai AE: three nights in Lisbon
"Find a hotel in Lisbon's Chiado for March 12 to 15, two adults, under €180 a night, breakfast included, rated 8.5 or more."
- Sites: booking.com, hotels.com, google.com/travel/hotels.
- Has to work: destination autocomplete, date-range calendar across two months, occupancy steppers, filter
  sheet with checkboxes and a price slider, sort menu, result cards read in full, a hotel page's room table.
- Stop: at the room table.

### 13. Grace Nwosu, 67, retired bookkeeper, Tampa FL: health plans
"Show me what a marketplace health plan would cost me next year. ZIP 33606, just me, about $41,000."
- Sites: healthcare.gov (see plans and prices), a city 311 form (report a streetlight out).
- Has to work: ZIP with county choice, multi-step wizard, household steppers, income field with currency
  formatting, yes/no radios, plan cards and filters; on 311, address lookup, category select, description
  textarea, optional photo upload.
- Stop: at the plan list; 311 before Submit.

### 14. Jake Novak, 22, student, Boston MA: a laptop under $900
"Compare 14-inch laptops under $900 with 16 GB RAM at Best Buy, Target and Amazon and tell me the best rated."
- Sites: bestbuy.com, target.com, amazon.com, walmart.com, newegg.com; reddit.com and rtings.com for opinions.
- Has to work: search, filter sheets with checkboxes and price ranges, sort, result lists read whole (Page
  text), spec tables, review summaries, blocked sites reported once and skipped, Reddit threads read with their
  comments.
- Stop: with the comparison.

### 15. Nina Becker, 30, graphic designer, Berlin DE: sneakers from a small brand
"Order the white wool runners in EU 39 from Allbirds, standard shipping to my address."
- Sites: allbirds.eu / allbirds.com (Shopify), another Shopify store, a WooCommerce demo store, amazon.de.
- Has to work: colour and size buttons (sold-out sizes marked), add to cart, cart drawer, guest checkout:
  email, country select, address fields with autocomplete suggestions, shipping-method radios, discount field,
  payment card fields inside iframes listed and numbered.
- Stop: at payment, nothing typed there.

### 16. Raj Menon, 35, product manager, Bengaluru IN: Bruno's food
"Reorder Bruno's usual chicken-and-rice packs from the pet food site and pay with my saved card."
- Sites: a subscription pet-food shop, a D2C shop with a Razorpay or PayU sheet, razorpay.com's and Stripe's
  public demo checkouts.
- Has to work: reorder from an account page (sign-in wall recognised), plan and quantity radio cards, a
  payment sheet in a cross-origin iframe read and numbered, method tabs (card, UPI, netbanking), an OTP page
  named as the user's step.
- Stop: when the payment sheet's fields are read.

### 17. Olivia Grant, 41, realtor, Dallas TX: a rental for a client
"Find 2-bed apartments in Uptown Dallas under $2,400 with in-unit laundry and message the first three for a tour."
- Sites: apartments.com, zillow.com, redfin.com, realtor.com.
- Has to work: place autocomplete, map results with a list toggle, price sliders or min/max selects, beds and
  amenities checkboxes in a filter sheet, listing page read whole, the contact form (name, email, phone, move-in
  date, message textarea).
- Stop: before "Send message".

### 18. Ben Olsen, 55, electrician, Minneapolis MN: what the truck is worth
"What is my 2018 Ford F-150 XLT SuperCrew 4WD with 84,000 miles worth as a trade-in? ZIP 55406."
- Sites: kbb.com, edmunds.com, carmax.com (offer), cars.com (search by make and model).
- Has to work: year, make, model, trim as dependent selects, mileage and ZIP fields, option checklists, colour
  swatches, condition radio cards, a value page with a gauge or chart read as numbers.
- Stop: at the value; before any step that asks for contact details.

### 19. Zoe Parker, 26, barista, Portland OR: Saturday night
"Find two tickets under $60 each for a concert in Portland this Saturday, or else a 7 pm movie with seats together."
- Sites: ticketmaster.com, seatgeek.com, eventbrite.com, fandango.com, amctheatres.com.
- Has to work: city and date filters, event lists, quantity select, seat maps (canvas or SVG) named as not
  readable and worked through the list view where there is one, showtime buttons, an Eventbrite registration
  form, queue and bot-check pages recognised.
- Stop: before checkout.

### 20. Sam Okafor, 48, sales director, Toronto CA: Vancouver and back
"Find a nonstop Toronto to Vancouver flight leaving Monday morning and returning Thursday evening, and a hotel near the convention centre."
- Sites: google.com/travel/flights, aircanada.com, kayak.com, expedia.ca, airbnb.com.
- Has to work: origin and destination comboboxes, round-trip calendar, passenger and cabin popovers, stops and
  time filters (sliders), results expanded for details, fare-class selection, the handover from a search site to
  the airline's own page in a new tab.
- Stop: with a flight selected, before traveller details.

## What the stories cover between them

| Area | Stories |
|---|---|
| Reading a long or structured page whole (results, tables, articles, comments) | 9, 12, 14, 18, 20 |
| Search boxes with suggestions, place and station autocomplete | 1, 2, 4, 5, 9, 11, 12, 15, 17, 20 |
| Native selects, long and dependent | 1, 7, 9, 18 |
| Custom dropdowns and comboboxes | 5, 7, 8, 11, 20 |
| Calendars, date ranges, date as separate fields, time pickers | 1, 2, 3, 5, 11, 12, 13, 17, 20 |
| Steppers, sliders, numeric and formatted fields | 2, 9, 12, 13, 17, 18, 20 |
| Radios, checkboxes, radio cards, switches | 3, 9, 10, 13, 15, 16, 18 |
| Multi-step wizards | 3, 7, 10, 11, 13, 18 |
| Long forms with validation errors | 6, 7, 8, 10, 15, 17 |
| File upload | 8, 10, 13 |
| Dialogs, drawers, filter sheets, popovers | 2, 4, 12, 14, 15, 17, 20 |
| iframes (payment, booking widgets), other hosts for sign-in | 5, 7, 15, 16 |
| New tabs and handovers between sites | 16, 20 |
| Canvas and maps | 17, 19 |
| Sign-in walls, bot checks, queue pages | 1, 7, 14, 16, 19 |
| PDFs | 6, 9 |
