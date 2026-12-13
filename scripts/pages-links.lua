-- Keep README links and images usable without copying repository files.
-- Raw HTML is dropped here (RawBlock/RawInline); unsafe URL schemes are dropped here.
local source = assert(os.getenv("PAGES_SOURCE_URL"))
local function scheme(url) return url:match("^%s*([%a][%w+.-]*):") end
local function relative(url)
  return not (scheme(url) or url:match("^%s*//") or url:match("^#"))
end
-- Links: http(s), mailto. Images: https only (the CSP blocks the rest). Directories resolve to /blob/main/<dir>, which GitHub redirects to the tree.
local function safe(url, image)
  local s = scheme(url)
  if not s then return not url:match("^%s*//") end -- protocol-relative: dropped
  s = s:lower()
  return (s == "https" and url:match("^%s*[hH][tT][tT][pP][sS]://")) or (not image and (s == "http" or s == "mailto"))
end
-- /docs/a.md and ../x become repo-root paths; ".." cannot climb above the root.
local function resolve(url)
  local path, rest = url:match("^([^?#]*)(.*)$")
  path = path:gsub("%%2[eE]", "."):gsub("%%2[fF]", "/"):gsub("\\", "/") -- encoded dots/slashes and backslashes
  local parts = {}
  for seg in path:gmatch("[^/]+") do
    if seg == ".." then table.remove(parts) elseif seg ~= "." then parts[#parts + 1] = seg end
  end
  local joined = table.concat(parts, "/"):gsub(" ", "%%20")
  if joined == "" then joined = "README.md" end -- "?x", "#x" or "/" point at the README itself
  return joined .. rest
end
function Link(link)
  if not safe(link.target) then return link.content end
  if relative(link.target) then link.target = source .. "/blob/main/" .. resolve(link.target) end
  return link
end
function Image(image)
  if image.src:match("^%s*#") or not safe(image.src, true) then return image.caption end
  if relative(image.src) then image.src = source .. "/raw/refs/heads/main/" .. resolve(image.src) end
  return image
end
function RawBlock() return {} end
function RawInline() return {} end
