-- Pandoc Lua filter: turn the LaTeX-only parts of Final-Report.md into native Word content.
-- Used by build-docx.sh. The PDF build (build.sh) does not use it.
--   title block (\begin{center} ... tabular)  -> Title/Subtitle paragraphs + info table
--   \begin{figure} with \includegraphics      -> image figure (PNG twin of the PDF)
--   \begin{figure} with tikzpicture           -> diagrams/out/persistence-chain.png
--   \begin{small} / \end{small}               -> dropped (Word keeps code blocks as they are)
--   \pending{text}                            -> bold dark-red "[text]"

local function latex_inlines(s)
  local doc = pandoc.read(s, "latex")
  return pandoc.utils.blocks_to_inlines(doc.blocks)
end

local function caption_of(text)
  local cap = text:match("\\caption{(.*)}%s*\\end{figure}")
  if not cap then return nil end
  return latex_inlines(cap)
end

local function figure(src, text)
  local cap = caption_of(text) or {}
  local img = pandoc.Image({}, src, "", { width = "100%" })
  return pandoc.Figure(pandoc.Plain({ img }), { long = { pandoc.Plain(cap) } })
end

local function para_style(style, inlines)
  return pandoc.Div({ pandoc.Para(inlines) }, { ["custom-style"] = style })
end

local function title_block(text)
  local blocks = {}
  local center = text:match("\\begin{center}(.-)\\end{center}") or ""
  local lines = {}
  for piece in (center .. "\\\\"):gmatch("(.-)\\\\") do
    -- each line looks like {\sffamily\bfseries\LARGE KubeVision}[3pt]
    local body = piece:gsub("^%[%w+%]", ""):match("{\\[^}]-%s(.+)}%s*$")
    if body then table.insert(lines, body) end
  end
  local styles = { "Title", "Subtitle", "Title Line 3" }
  for i, l in ipairs(lines) do
    table.insert(blocks, para_style(styles[math.min(i, 3)], latex_inlines(l)))
  end
  -- Info rows "\textbf{Label:} & value\\" -> "Label:<tab>value" in the "Report Info" style,
  -- whose tab stop and hanging indent line the values up like the PDF's two-column tabular.
  local tab = text:match("\\begin{tabular}%b{}(.-)\\end{tabular}") or ""
  for row in tab:gmatch("(.-)\\\\") do
    local label, value = row:match("^%s*(.-)%s*&%s*(.-)%s*$")
    if label then
      local inl = latex_inlines(label)
      table.insert(inl, pandoc.RawInline("openxml", "<w:r><w:tab/></w:r>"))
      value = value:gsub("\\quad%s*", "\u{2003}\u{2003}")  -- the LaTeX reader drops \quad
      for _, x in ipairs(latex_inlines(value)) do table.insert(inl, x) end
      table.insert(blocks, para_style("Report Info", inl))
    end
  end
  -- \hrule: a full-width rule drawn as the bottom border of an empty paragraph.
  table.insert(blocks, pandoc.RawBlock("openxml",
    '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="000000"/>'
    .. '</w:pBdr><w:spacing w:before="0" w:after="120"/><w:rPr><w:sz w:val="4"/></w:rPr></w:pPr></w:p>'))
  return blocks
end

function RawBlock(el)
  if el.format ~= "latex" then return nil end
  local t = el.text
  if t:match("\\begin{center}") then return title_block(t) end
  if t:match("^%s*\\begin{small}%s*$") or t:match("^%s*\\end{small}%s*$") then return {} end
  if t:match("\\begin{figure}") then
    local src = t:match("\\includegraphics%b[]{(.-)%.pdf}")
    if src then return figure(src .. ".png", t) end
    if t:match("tikzpicture") then
      return figure("../../diagrams/out/persistence-chain.png", t)
    end
  end
  io.stderr:write("docx-filter: unhandled LaTeX block dropped:\n" .. t .. "\n")
  return {}
end

local function xml_escape(s)
  return (s:gsub("&", "&amp;"):gsub("<", "&lt;"):gsub(">", "&gt;"))
end

function RawInline(el)
  if el.format ~= "latex" and el.format ~= "tex" then return nil end
  local p = el.text:match("^\\pending(%b{})$")
  if p then
    local txt = xml_escape("[" .. p:sub(2, -2) .. "]")
    return pandoc.RawInline("openxml",
      '<w:r><w:rPr><w:b/><w:color w:val="A01414"/></w:rPr><w:t xml:space="preserve">'
      .. txt .. '</w:t></w:r>')
  end
  return latex_inlines(el.text)
end

-- The PDF suppresses \maketitle; the title block above replaces it here too.
function Meta(m)
  m.title = nil
  return m
end
