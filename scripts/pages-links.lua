-- Keep README links and images usable without copying repository files.
-- Raw HTML is dropped here (RawBlock/RawInline); unsafe URL schemes are dropped here.
local source = assert(os.getenv("PAGES_SOURCE_URL"))
local function scheme(url) return url:match("^%s*([%a][%w+.-]*):") end
local function relative(url)
  return not (scheme(url) or url:match("^%s*//") or url:match("^#"))
end
-- Relative links are copied as written, so they must be written from the top of the repository: any other form stops the build, even one that GitHub would open.
local function plain(url)
  if url:match("^[/?]") or url:match("[ \t\r\n\\]") or ("/" .. url:match("^[^?#]*"):gsub("%%2[eE]", ".") .. "/"):find("/../", 1, true) then
    error("README link not written from the top of the repository: " .. url)
  end
  return url
end
-- Links: http(s), mailto. Images: https only (the CSP blocks the rest). Directories resolve to /blob/main/<dir>, which GitHub redirects to the tree.
local function safe(url, image)
  local s = scheme(url)
  if not s then return not url:match("^%s*//") end -- protocol-relative: dropped
  s = s:lower()
  return (s == "https" and url:match("^%s*[hH][tT][tT][pP][sS]://")) or (not image and (s == "http" or s == "mailto"))
end
function Link(link)
  if not safe(link.target) then return link.content end
  if relative(link.target) then link.target = source .. "/blob/main/" .. plain(link.target) end
  return link
end
function Image(image)
  if image.src:match("^%s*#") or not safe(image.src, true) then return image.caption end
  if relative(image.src) then image.src = source .. "/raw/refs/heads/main/" .. plain(image.src) end
  return image
end
-- A short command stays on one line: a browser cuts --history after its hyphens.
function Code(code)
  if #code.text < 25 then code.classes = { "short" } end
  return code
end
function RawBlock() return {} end
function RawInline() return {} end
