# Popular websites penrose should handle in Chrome

A working list for testing how penrose reads, navigates and fills websites in Chrome on the phone. US first,
then other large markets. "Input" names what a visitor has to enter or operate there, which is where a text
reader and a synthetic tap or type most often go wrong. Sites marked **wall** usually refuse an automated
browser (bot check, captcha) or do nothing without a sign-in: they test how a blocked page is reported, not
how it is filled.

The second half lists the widget libraries behind those inputs and a public demo page for each, so a fix can be
checked on the widget itself without touching a real business's form.

## Search, reference, news (reading)

| Site | Input |
|---|---|
| google.com (search, Flights, Hotels, Maps on the web) | search box with suggestions, date grid, place autocomplete, filters |
| bing.com, duckduckgo.com | search box, filters |
| wikipedia.org | search with suggestions; long articles, data tables, footnotes |
| reddit.com | search, sort menus, "read more" expanders, comment trees; app banner |
| youtube.com (mobile web) | search, filters; app banner |
| nytimes.com, cnn.com, bbc.com, theguardian.com | consent banners, paywall overlays, live blogs |
| weather.com, weather.gov | place search, hourly tabs |
| imdb.com, rottentomatoes.com, justwatch.com | search suggestions, filter chips, carousels |
| espn.com | score tabs, tables |
| stackoverflow.com, github.com | search, code blocks, tabs |
| medium.com, substack.com | sign-in overlays, long reads |
| irs.gov, usa.gov, cdc.gov, nih.gov | long pages, PDFs, accordions |

## Shopping

| Site | Input |
|---|---|
| amazon.com (and .de, .co.uk, .in, .ca) | search suggestions, filter sheet, variant buttons, quantity select, address form, sign-in |
| walmart.com | **wall** often; search, store picker by ZIP, fulfilment toggles |
| target.com | search, store picker, variant swatches, cart drawer |
| bestbuy.com | **wall** often; filters, compare checkboxes, store availability |
| ebay.com | search, filters, bid/quantity field, variant selects |
| etsy.com | search, personalisation text field, variant selects |
| costco.com, samsclub.com | membership wall, ZIP delivery check |
| homedepot.com, lowes.com | store picker, quantity stepper, filters, tool rental form |
| ikea.com | search, store stock check, planner (canvas) |
| wayfair.com, chewy.com, sephora.com, nike.com, zara.com, hm.com | size/colour swatches, size guides in dialogs, quantity steppers |
| apple.com/shop | multi-step configurator (radio cards), trade-in wizard |
| Shopify stores (allbirds.com, gymshark.com and most small brands) | variant buttons, cart drawer, guest checkout: email, address with autocomplete, shipping radio, card fields in iframes |
| WooCommerce stores | select variants, coupon field, checkout form with country/state selects |
| aliexpress.com, temu.com, shein.com | **wall** often; popups, spin wheels, app banners |
| flipkart.com, myntra.com, ajio.com (India) | search, filter sheets, pincode check, size chips |
| mercadolibre.com (Latin America), rakuten.co.jp, zalando.de, argos.co.uk | search, filters, postcode check |

## Groceries, food, local services

| Site | Input |
|---|---|
| instacart.com | address/ZIP gate, store picker, quantity steppers |
| doordash.com, ubereats.com, grubhub.com | address autocomplete gate, option dialogs (radio/checkbox with required groups), tip field |
| dominos.com, pizzahut.com, chipotle.com, starbucks.com | store locator, product builders (toppings, sizes), order type toggles |
| opentable.com, resy.com, yelp.com | party-size select, date picker, time select, reservation form |
| tock, sevenrooms and restaurant booking widgets (embedded iframes) | calendar grid, time-slot buttons, guest form |
| thumbtack.com, angi.com, taskrabbit.com | multi-step question wizard, ZIP, date choices |
| urbancompany.com (India, UAE) | city picker, service option sheets, slot picker, checkout |
| Local business sites on Wix, Squarespace, WordPress (plumbers, dentists, salons) | contact and quote forms, booking widgets (Calendly, Acuity, Square Appointments, Booksy, Vagaro) |

## Travel

| Site | Input |
|---|---|
| google.com/travel/flights, /hotels | airport autocomplete, two-month calendar, passenger steppers, sliders |
| expedia.com, kayak.com, priceline.com, skyscanner.com | **wall** sometimes; place autocomplete, date range, travellers popover, filter sheet |
| booking.com, hotels.com, airbnb.com, vrbo.com | destination autocomplete, date range calendar, guest steppers, map, filter sheet |
| united.com, delta.com, aa.com, southwest.com, alaskaair.com, jetblue.com | booking search (airport combobox, calendar), **check-in form** (confirmation code + last name), seat map, trip lookup |
| ryanair.com, easyjet.com, lufthansa.com, emirates.com, airindia.com, goindigo.in, akasaair.com | same, plus consent banners and many upsell steps |
| amtrak.com, thetrainline.com, bahn.de, sncf-connect.com, irctc.co.in | station autocomplete, date and time pickers, passenger/railcard selects; IRCTC: sign-in and captcha **wall** |
| greyhound.com, flixbus.com, megabus.com | city autocomplete, date picker |
| enterprise.com, hertz.com, turo.com | location autocomplete, date+time pickers, age select |
| uber.com, lyft.com (web) | sign-in **wall**; fare estimator with place autocomplete |
| viator.com, getyourguide.com, tripadvisor.com | date picker, participant steppers, long review lists |
| disney, museum and attraction ticket pages | date grid with availability, ticket-type steppers, timed entry slots |

## Tickets and events

| Site | Input |
|---|---|
| ticketmaster.com, livenation.com, axs.com | **wall** often; seat map (canvas/SVG), quantity select, queue page |
| seatgeek.com, stubhub.com, vividseats.com | filters, quantity select, map |
| eventbrite.com, meetup.com, lu.ma | search, ticket quantity select, registration form |
| fandango.com, amctheatres.com, regmovies.com | ZIP/theatre picker, date strip, showtime buttons, seat map |
| bookmyshow.com, district.in (India) | city picker, date strip, seat layout |

## Jobs and professional

| Site | Input |
|---|---|
| linkedin.com | sign-in **wall** for most; search, Easy Apply multi-step dialog, message composer |
| indeed.com, glassdoor.com, ziprecruiter.com | **wall** often; what/where search, filters, apply flow |
| Greenhouse, Lever, Ashby, Workday, SmartRecruiters, iCIMS job pages | long application form: text, phone, location autocomplete, custom selects (React-Select), resume **file upload**, EEO selects, consent checkboxes; Workday: account wall and multi-page wizard |
| usajobs.gov | search, filters, login.gov wall |
| upwork.com, fiverr.com | search, filters, sign-in wall |

## Homes, cars, classifieds

| Site | Input |
|---|---|
| zillow.com, redfin.com, realtor.com, apartments.com, trulia.com | **wall** sometimes; place autocomplete, map, price sliders, filter sheet, contact-agent form |
| rightmove.co.uk, 99acres.com, magicbricks.com, immobilienscout24.de | same |
| cars.com, autotrader.com, carvana.com, carmax.com, cargurus.com | make/model selects, ZIP, range sliders, payment calculators |
| kbb.com, edmunds.com | year/make/model wizard, mileage, ZIP, option checklists |
| craigslist.org, facebook.com/marketplace, offerup.com | search, category selects, reply forms; Marketplace: sign-in wall |

## Health, pharmacy, insurance

| Site | Input |
|---|---|
| cvs.com, walgreens.com, riteaid.com | vaccine/appointment scheduler (date of birth, ZIP, screening questionnaire with radios, slot picker), prescription sign-in wall |
| zocdoc.com, healthgrades.com | specialty/insurance comboboxes, slot grid, booking form |
| healthcare.gov | "see plans" wizard: ZIP, household steppers, income fields, radios |
| goodrx.com, webmd.com, mayoclinic.org | drug search with suggestions, dosage selects; long articles |
| One Medical, Kaiser, MyChart portals | sign-in **wall** |
| progressive.com, geico.com, statefarm.com, policygenius.com | long quote wizards: address autocomplete, date of birth, VIN, radios, selects (personal data: fill, never submit) |

## Government, utilities, post

| Site | Input |
|---|---|
| usps.com | tracking, **Hold Mail** and change-of-address forms, price calculator (ZIP, date, weight), sign-in for some |
| ups.com, fedex.com, dhl.com | tracking field, rate quote (addresses, weight, dimensions), schedule a pickup, claim forms |
| State DMV sites and scheduling vendors (Q-Less, Qmatic, NEMO-Q, Applus) | appointment wizard: service radio, office select, calendar, slot, contact form; many captchas |
| travel.state.gov, uscis.gov, tsa.gov | wizards, case-status field, PDFs |
| gov.uk | step-by-step question pages (radio + Continue), date as three fields, postcode lookup |
| City 311 and utility sites (outage report, bulk pickup, start/stop service) | address lookup, map pin, category selects, description textarea, photo upload |
| ssa.gov, irs.gov account, login.gov, id.me | identity **wall**: out of scope |
| parivahan.gov.in, passportindia.gov.in, uidai.gov.in (India) | captcha and OTP **wall** |

## Appliance and product support

| Site | Input |
|---|---|
| lg.com, samsung.com, whirlpool.com, geappliances.com, bosch-home.com | repair request: product category and model selects (dependent dropdowns), symptom select, address, date/slot picker, serial number; often a separate sign-in host |
| apple.com/support, support.google.com, dell.com, hp.com | product pickers, serial lookup, chat widgets |
| SAP, Salesforce, ServiceNow and Zendesk customer portals (many brands' service portals) | framework widgets: UI5 selects and date pickers, Lightning comboboxes, ticket forms with attachments |
| Chat widgets (Intercom, Zendesk, Drift, LiveChat, brand chatbots) | iframe composer, quick-reply buttons |

## Money (read and compare only)

| Site | Input |
|---|---|
| nerdwallet.com, bankrate.com | calculators: sliders, numeric fields, selects |
| paypal.com, venmo.com, banks, brokerages | sign-in **wall**; out of scope for penrose |
| Payment sheets inside shops: Stripe, Shop Pay, PayPal, Razorpay, PayU, Adyen, Klarna | card fields in cross-origin iframes, 3-D Secure pages, UPI/OTP pages |

## Social, messaging, mail (web)

| Site | Input |
|---|---|
| x.com, instagram.com, facebook.com, tiktok.com, pinterest.com | sign-in **wall** for most; search, composer (contenteditable), infinite feeds, app banners |
| mail.google.com, outlook.live.com (mobile web) | composer, recipient chips, attachments |
| web.whatsapp.com, messenger.com | QR or sign-in wall |
| docs.google.com/forms, typeform.com, jotform.com, surveymonkey.com, airtable forms, tally.so, Microsoft Forms | every form control there is: radio, checkbox, dropdown, linear scale, grid, date, time, file upload, multi-page |
| calendly.com, cal.com, doodle.com | calendar grid, slot buttons, time-zone select, invitee form |

## Subscriptions and accounts

| Site | Input |
|---|---|
| netflix.com, spotify.com, disneyplus.com, hulu.com | sign-in wall, plan pickers, payment update forms |
| verizon.com, att.com, t-mobile.com, xfinity.com, spectrum.com | address serviceability check, plan configurators, bill-pay sign-in wall |
| Electric, gas, water utilities | start/stop/transfer service forms, outage report |
| namecheap.com, godaddy.com, squarespace.com | domain search, cart, long checkout |

## Education and community

| Site | Input |
|---|---|
| School, camp and class registration (ActiveNet, Sawyer, Jackrabbit, Google Forms) | multi-page forms with child details, session pickers, waivers (scroll + checkbox), signature pads (canvas) |
| coursera.org, udemy.com, khanacademy.org | search, filters, sign-in wall |
| Library catalogues (BiblioCommons, SirsiDynix, OverDrive) | search, hold forms, card-number sign-in |

## The widgets behind the inputs

Each line: what it is, where it is common, and a public page to try it on.

| Widget | Where | Demo |
|---|---|---|
| Native `<select>`, long lists (countries, states), dependent selects | everywhere | selenium.dev/selenium/web/web-form.html, demoqa.com/select-menu |
| Native `date`, `time`, `datetime-local`, `month`, `number`, `range`, `color`, `file` inputs | government, small-business forms | selenium.dev/selenium/web/web-form.html, mdn "input" examples |
| Date as three fields or three selects (day, month, year) | gov.uk, pharmacies, insurers | design-system.service.gov.uk/components/date-input |
| Calendar grids: flatpickr, react-datepicker, Material UI, Ant Design, Airbnb react-dates, jQuery UI, Pikaday, Bootstrap datepicker | travel, bookings | flatpickr.js.org, reactdatepicker.com, mui.com/x/react-date-pickers, ant.design/components/date-picker, jqueryui.com/datepicker |
| Custom dropdowns: React-Select, Select2, Chosen, Headless UI Listbox, Radix Select, MUI Select, Ant Select, Downshift | job forms, admin portals | react-select.com/home, select2.org/getting-started/basic-usage, mui.com/material-ui/react-select, ant.design/components/select |
| Autocomplete / typeahead: Google Places, Algolia, MUI Autocomplete, jQuery UI Autocomplete, Awesomplete, airport and station pickers | addresses, travel | mui.com/material-ui/react-autocomplete, jqueryui.com/autocomplete, developers.google.com Places Autocomplete sample |
| Phone fields with a country picker: intl-tel-input, react-phone-number-input | sign-up, checkout | intl-tel-input.com |
| Masked and formatted fields: Cleave, IMask, react-number-format (dates, cards, currency) | checkout, quotes | imask.js.org, nosir.github.io/cleave.js |
| One-time-code boxes: one digit per input, auto-advance | sign-in | several UI kits' "OTP input" demos |
| Steppers and counters (+ / −), quantity fields | travel guests, carts | mui.com/base-ui/react-number-input |
| Sliders, dual-thumb range sliders: noUiSlider, rc-slider, MUI Slider | price filters, calculators | refreshless.com/nouislider, mui.com/material-ui/react-slider |
| Switches, custom checkboxes and radios, radio cards, chips, segmented controls | everywhere | mui.com/material-ui/react-switch, getbootstrap.com/docs/5.3/forms/checks-radios |
| Accordions, tabs, "show more", `<details>` | product pages, FAQs | getbootstrap.com/docs/5.3/components/accordion |
| Modals, bottom sheets, drawers, popovers, tooltips, toasts | everywhere | getbootstrap.com/docs/5.3/components/modal, mui.com/material-ui/react-drawer |
| Menus that open on hover, mega menus, hamburger drawers | shops | the-internet.herokuapp.com/hovers |
| Carousels and horizontally scrolling rows: Swiper, Slick | shops, media | swiperjs.com/demos |
| Infinite scroll, "load more", virtualised lists | feeds, search results | the-internet.herokuapp.com/infinite_scroll |
| Rich text editors: contenteditable, Quill, TinyMCE, CKEditor, ProseMirror, Draft.js, Lexical | mail, reviews, support tickets | quilljs.com, tiptap.dev, playground.lexical.dev |
| File upload: plain input, dropzones (Dropzone.js, Uppy, FilePond) | job forms, claims | the-internet.herokuapp.com/upload, uppy.io/examples |
| JavaScript dialogs: alert, confirm, prompt, beforeunload | older sites, admin tools | the-internet.herokuapp.com/javascript_alerts |
| New tabs and popup windows (target=_blank, window.open), OAuth popups | sign-in, payments, PDFs | the-internet.herokuapp.com/windows |
| iframes: same-origin, cross-origin, nested (payment fields, booking widgets, chat, captcha) | checkout, bookings | the-internet.herokuapp.com/nested_frames, checkout.stripe.dev |
| Shadow DOM and web components (Shoelace, Lit, Salesforce Lightning, Ionic, SAP UI5 web components) | portals, design systems | shoelace.style, the-internet.herokuapp.com/shadowdom |
| Canvas and SVG surfaces: seat maps, maps, signature pads, charts | tickets, waivers | szimek.github.io/signature_pad |
| Drag and drop, sortable lists, swipe-to-confirm | kanban, captchas | the-internet.herokuapp.com/drag_and_drop |
| Tables: sortable, paginated, sticky headers, responsive stacked rows | fares, schedules, statements | datatables.net, the-internet.herokuapp.com/tables |
| Sticky headers and footers, cookie and consent banners, app-install banners, newsletter popups, chat bubbles covering buttons | everywhere | most news and shop sites |
| PDFs opened in the tab or downloaded | boarding passes, forms, statements | irs.gov forms, w3.org dummy.pdf |
| Bot checks: reCAPTCHA, hCaptcha, Cloudflare Turnstile, Akamai and PerimeterX pages | high-traffic shops, tickets | google.com/recaptcha/api2/demo (report as blocked, never solve) |
