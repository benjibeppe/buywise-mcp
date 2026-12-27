// Each function is injected separately by chrome.scripting.executeScript.
// Keep helpers inside their caller. Never return page HTML or form values.
function readCart() {
  const clean = node => node?.textContent?.replace(/\s+/g, " ").trim() || "";
  const error = {error: "Carrello Amazon non verificabile. Apri il carrello e controlla l'accesso."};
  if (location.origin !== "https://www.amazon.it" ||
      !/^\/(?:gp\/cart\/view\.html|cart)(?:\/|$)/.test(location.pathname) ||
      document.readyState !== "complete" ||
      document.querySelector('#captchacharacters, form[action*="validateCaptcha"], #ap_signin_form, #ap_email, #ap_password') ||
      !clean(document.querySelector("#nav-link-accountList-nav-line-1")) ||
      (!clean(document.querySelector("#nav-link-accountList-nav-line-1")) || /accedi|sign in/i.test(clean(document.querySelector("#nav-link-accountList-nav-line-1"))))) return error;

  const count = clean(document.querySelector("#nav-cart-count"));
  if (!/^\d+$/.test(count)) return error;
  const carts = document.querySelectorAll("#sc-active-cart");
  if (carts.length !== 1) return error;
  const rows = carts[0].querySelectorAll(".sc-list-item, [data-itemtype='active']");
  if (!rows.length && !carts[0].querySelector(".sc-your-amazon-cart-is-empty, .sc-empty-cart-header, #sc-empty-cart")) return error;
  const items = [];
  for (const row of rows) {
    const asin = row.dataset.asin;
    const title = clean(row.querySelector(".sc-product-title .a-truncate-full")) ||
                  clean(row.querySelector(".sc-product-title .a-truncate-cut, .sc-product-title:not(:has(.a-truncate))"));
    if (!/^[A-Z0-9]{10}$/.test(asin || "") || !title ||
        items.some(item => item.asin === asin) || row.dataset.removed === "true") return error;
    const quantities = [row.dataset.quantity,
      ...Array.from(row.querySelectorAll('select[name="quantity"], input[name="quantity"]'), n => n.value),
      ...Array.from(row.querySelectorAll('[data-a-selector="quantity"], .sc-action-quantity .a-dropdown-prompt'), clean)
    ].filter(x => x !== undefined && x !== "");
    if (new Set(quantities).size !== 1 || !/^[1-9]\d{0,3}$/.test(quantities[0])) {
      return {error: "Quantità del carrello assente o incoerente."};
    }
    const prices = new Set(Array.from(row.querySelectorAll(".sc-product-price"), clean));
    const m = prices.size === 1 && [...prices][0].match(/^(\d{1,3}(?:\.\d{3})*|\d+),(\d{2})\s*€$/);
    const price = m ? Number(m[1].replaceAll(".", "") + m[2]) : null;
    items.push({asin, title, qty: Number(quantities[0]), price: Number.isSafeInteger(price) ? price : null,
      seller: clean(row.querySelector(".sc-product-seller a, .sc-product-seller-name, a[href*='seller=']")) ||
              clean(row.querySelector(".sc-product-seller")).replace(/^Venduto da:\s*/i, "") || null});
  }
  if (items.reduce((sum, item) => sum + item.qty, 0) !== Number(count)) return error;
  return {items};
}

function productAction(expected, add) {
  const error = {error: "Offerta Amazon non verificata. Nessun articolo aggiunto."};
  const clean = node => node?.textContent?.replace(/\s+/g, " ").trim() || "";
  const one = (scope, selector) => {
    const nodes = scope.querySelectorAll(selector);
    return nodes.length === 1 ? nodes[0] : null;
  };
  if (!expected || typeof add !== "boolean" ||
      typeof expected.asin !== "string" || !/^[A-Z0-9]{10}$/.test(expected.asin) ||
      !Number.isSafeInteger(expected.price) || expected.price <= 0 ||
      !Number.isSafeInteger(expected.qty) || expected.qty < 1 ||
      ![expected.title, expected.seller].every(s => typeof s === "string" && s.trim())) return error;
  const {asin, title, price, seller, qty} = expected;
  function verify() {
    if (location.origin !== "https://www.amazon.it" || document.readyState !== "complete" ||
        location.pathname.match(/\/(?:dp|gp\/product)\/([A-Z0-9]{10})(?:\/|$)/)?.[1] !== asin ||
        document.querySelector('#captchacharacters, form[action*="validateCaptcha"], #ap_signin_form, #ap_email, #ap_password') ||
        !clean(document.querySelector("#nav-link-accountList-nav-line-1")) ||
        (!clean(document.querySelector("#nav-link-accountList-nav-line-1")) || /accedi|sign in/i.test(clean(document.querySelector("#nav-link-accountList-nav-line-1")))) ||
        clean(one(document, "h1#title #productTitle")) !== title) return null;
    const form = one(document, "#buybox form#addToCart");
    if (!form || form.method !== "post" ||
        form.querySelectorAll('input[name^="items["][name$="[asin]"]').length !== 1 ||
        form.querySelector('input[type="radio"][name*="sns" i]:checked, [name="isSubscribeAndSave"][value="1"]')) return null;
    const field = name => one(form, 'input[name="' + name + '"]')?.value;
    const base = "items[0.base]";
    const amount = field(base + "[customerVisiblePrice][amount]");
    const offer = field("offerListingID");
    const visible = clean(one(form, "#corePrice_feature_div .a-price:not(.a-text-price) .a-offscreen"));
    const match = visible.match(/^(\d{1,3}(?:\.\d{3})*|\d+),(\d{2})\s*€$/);
    if (field("ASIN") !== asin || field(base + "[asin]") !== asin ||
        !offer || field(base + "[offerListingId]") !== offer ||
        !match || Number(match[1].replaceAll(".", "") + match[2]) !== price ||
        field(base + "[customerVisiblePrice][currencyCode]") !== "EUR" ||
        !/^\d+(?:\.\d{1,2})?$/.test(amount || "") || Number(amount) !== price / 100) return null;

    const merchant = one(form, "#merchantInfoFeature_feature_div");
    if (merchant?.dataset.csaCAsin !== asin) return null;
    const names = [...merchant.querySelectorAll(".offer-display-feature-text-message")];
    if (!names.length || names.some(n => clean(n) !== seller)) return null;
    for (const link of merchant.querySelectorAll("a#sellerProfileTriggerId")) {
      if (!URL.canParse(link.href)) return null;
      const url = new URL(link.href);
      if (url.origin !== location.origin || !field("merchantID") ||
          url.searchParams.get("seller") !== field("merchantID") ||
          (url.searchParams.has("asin") && url.searchParams.get("asin") !== asin)) return null;
    }

    const select = one(form, 'select#quantity[name="quantity"]');
    const button = one(document, "#add-to-cart-button");
    if (!select || select.form !== form || select.matches(":disabled") ||
        ![...select.options].some(o => o.value === String(qty) && !o.disabled) ||
        !button || button.form !== form || button.name !== "submit.add-to-cart" ||
        button.type !== "submit" || button.matches(":disabled") ||
        button.closest('[hidden], [aria-disabled="true"], .a-button-disabled') ||
        !button.getClientRects().length ||
        !/^\/cart\/add-to-cart(?:\/ref=[\w.-]+)?$/.test(button.getAttribute("formaction") || "") ||
        !URL.canParse(button.formAction) || new URL(button.formAction).origin !== location.origin) return null;
    return {select, button, hiddenQty: field(base + "[quantity]")};
  }
  let state = verify();
  if (!state) return error;
  if (add) {
    if (state.select.value !== String(qty)) {
      state.select.value = String(qty);
      state.select.dispatchEvent(new Event("change", {bubbles: true}));
      state = verify();
    }
    if (!state || state.select.value !== String(qty) || state.hiddenQty !== String(qty)) return error;
    state.button.click();
  }
  return {asin, title, price, seller, qty};
}
