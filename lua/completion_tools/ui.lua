local M = {}
local float = require("base_tools.float")
local base_text = require("base_tools.text")
local has_markdown, base_markdown = pcall(require, "base_tools.markdown")
local has_preview, preview_window = pcall(require, "base_tools.preview")
local document_window = has_preview and preview_window or float
local document_markdown = { rule_highlight = "CompletionToolsDocBorder" }
local document_scrollbar = {
  track_highlight = "CompletionToolsDocBorder",
  thumb_highlight = "CompletionToolsDocScrollThumb",
}

-- Older base-tools checkouts have the preview and scrollbar without the shared footer indicator.
local doc_border_labels
if has_preview then
  local ok, label = pcall(require, "base_tools.label")
  local percent = ok and label.scroll_percent({ fallback = "below", highlight = "CompletionToolsDocBorder" })
  if percent and percent.fallback == "below" then
    doc_border_labels = { bottom = { right = percent } }
  end
end

--- Status displayed in the completion menu footer.
---@class completion_tools.MenuStatus
---@field text string Text or icon displayed in the footer.
---@field highlight string Highlight group for the footer text.
---@field frames? string[] Non-empty sequence of animation frames appended to the text in turn.
---@field label? string Human-readable status for diagnostics.

local ns = vim.api.nvim_create_namespace("completion-tools-menu")
local doc_ns = vim.api.nvim_create_namespace("completion-tools-documentation")
local doc_rules_ns = vim.api.nvim_create_namespace("completion-tools-documentation-rules")
local doc_rule_spacing_ns = vim.api.nvim_create_namespace("completion-tools-documentation-rule-spacing")
local menu, doc, buf, doc_buf
local viewport = 1
local geometry, doc_item, doc_content
---@type completion_tools.MenuStatus|nil
local menu_status
local menu_source_group
local doc_view, doc_token, doc_media
local doc_lines, doc_language, doc_markdown, doc_rules_width
local doc_position, doc_footer
local frame_items, frame_selected
local frame_layout, frame_lines, frame_spans, frame_config
local frame_footer
local shrink_timer, shrink_token
local status_timer, status_token, status_frame = nil, nil, 1
local render = require("completion_tools.render")

local function cancel_shrink()
  shrink_token = nil
  if shrink_timer and not shrink_timer:is_closing() then
    shrink_timer:stop()
    shrink_timer:close()
  end
  shrink_timer = nil
end

local function valid(view)
  return view ~= nil and view:valid()
end

local function stop_status_animation()
  status_token = nil
  if status_timer and not status_timer:is_closing() then
    status_timer:stop()
    status_timer:close()
  end
  status_timer, status_frame = nil, 1
end

local function status_text()
  if not menu_status then
    return ""
  end
  local frame = menu_status.frames and menu_status.frames[status_frame] or nil
  return menu_status.text .. (frame and " " .. frame or "")
end

local function sync_footer(width)
  if not (menu_source_group or menu_status or frame_footer) then
    return
  end

  local status = menu_status and base_text.clip(" " .. status_text() .. " ", width) or ""
  -- Reserve room for the status before handing the slots to base-tools.
  local space = width - vim.fn.strdisplaywidth(status) - 2
  local name = menu_source_group and base_text.clip(menu_source_group, space) or ""
  local left = name ~= "" and " " .. name .. " " or false
  local right = status ~= "" and { { status, menu_status.highlight } } or false
  local previous = frame_footer or { left = false, right = false }
  local changed = {}
  if left ~= previous.left then
    changed.left = left
  end
  if not vim.deep_equal(right, previous.right) then
    changed.right = right
  end
  if next(changed) then
    menu:set_border_labels({ bottom = changed })
  end
  frame_footer = (left or right) and { left = left, right = right } or nil
end

local function sync_status_animation()
  if not valid(menu) or not menu_status or not menu_status.frames then
    stop_status_animation()
    return
  end
  if status_timer then
    return
  end

  local token = {}
  status_token = token
  status_timer = vim.uv.new_timer()
  status_timer:start(
    80,
    80,
    vim.schedule_wrap(function()
      if status_token ~= token then
        return
      end
      if not valid(menu) or not menu_status or not menu_status.frames then
        stop_status_animation()
        return
      end

      status_frame = status_frame % #menu_status.frames + 1
      sync_footer(vim.api.nvim_win_get_width(menu.win))
    end)
  )
end

local function scratch(id, filetype)
  if id and vim.api.nvim_buf_is_valid(id) then
    return id
  end

  return float.scratch({ filetype = filetype })
end

function M.highlights()
  for name, target in pairs({
    CompletionToolsSelected = "PmenuSel",
    CompletionToolsSource = "Comment",
    CompletionToolsDocScrollThumb = "Title",
  }) do
    vim.api.nvim_set_hl(0, name, { default = true, link = target })
  end
  -- Foreground-only syntax groups preserve the selected row's PmenuSel background.
  require("completion_tools.theme").highlights()
  vim.api.nvim_set_hl(0, "CompletionToolsMatch", { default = true, bold = true, underline = true })
  vim.api.nvim_set_hl(0, "CompletionToolsDeprecated", { default = true, strikethrough = true })
  require("completion_tools.kinds").highlights()
end

local function clear_doc_footer()
  if doc_footer and valid(doc) then
    doc:update({ footer = "" })
  end
  doc_footer = nil
end

local function close_doc_position()
  if doc_position then
    doc_position:close()
    doc_position = nil
  end
end

local function update_doc_position(position)
  if not position then
    clear_doc_footer()
    close_doc_position()
    return
  end

  local label = ("%d%%"):format(math.floor(position.progress * 100))
  local config = vim.api.nvim_win_get_config(doc.win)
  if type(config.border) == "table" and config.border[6] ~= "" then
    close_doc_position()
    local footer = { { " " .. label .. " ", "CompletionToolsDocBorder" } }
    if not vim.deep_equal(config.footer, footer) then
      doc:update({ footer = footer, footer_pos = "right" })
    end
    doc_footer = true
    return
  end

  clear_doc_footer()
  local width = vim.api.nvim_win_get_width(doc.win)
  label = base_text.clip(label, width)
  local cells = vim.fn.strdisplaywidth(label)
  local placement = {
    relative = "win",
    win = doc.win,
    row = position.visible,
    col = width - cells,
    width = cells,
    height = 1,
    style = "minimal",
    border = "none",
    focusable = false,
    mouse = false,
    zindex = (config.zindex or 50) + 1,
  }
  if valid(doc_position) then
    doc_position:update(placement)
  else
    placement.noautocmd = true
    doc_position = float.open({
      config = placement,
      win_options = { winhighlight = "Normal:CompletionToolsDocBorder" },
    })
  end
  vim.api.nvim_buf_set_lines(doc_position.buf, 0, -1, false, { label })
end

local function close_doc_view()
  doc_token = nil
  if doc_view then
    doc_view:close()
    doc_view = nil
  end
end
function M.hide_documentation()
  close_doc_view()
  close_doc_position()
  if doc then
    doc:close()
  end
  doc, doc_item, doc_content, doc_media, doc_footer = nil, nil, nil, nil, nil
  doc_lines, doc_language, doc_markdown = nil, nil, nil
end

--- Update the footer status and synchronize its animation timer.
---@param status completion_tools.MenuStatus|nil Pass nil to clear the status.
function M.set_status(status)
  menu_status = status
  sync_status_animation()
end

function M.set_source_group(name)
  menu_source_group = name
end

function M.hide()
  stop_status_animation()
  menu_status, menu_source_group, frame_footer = nil, nil, nil
  cancel_shrink()
  if menu then
    menu:close()
  end
  menu, viewport, geometry = nil, 1, nil
  frame_items, frame_selected = nil, nil
  frame_layout, frame_lines, frame_spans, frame_config = nil, nil, nil, nil
  M.hide_documentation()
end

function M.visible()
  return valid(menu)
end

function M.is_inverse()
  return M.visible() and geometry and geometry.inverse or false
end

local function placement(count, width, ctx, config)
  if vim.o.columns < 8 or vim.o.lines < 6 then
    return
  end
  local opts = config.menu
  local screen, cursor, input_top, input_bottom, anchor_col
  if ctx.mode == "cmdline" then
    local anchor
    if config.cmdline.get_anchor then
      local ok, value = pcall(config.cmdline.get_anchor, ctx)
      if
        ok
        and type(value) == "table"
        and type(value.row) == "number"
        and type(value.col) == "number"
        and type(value.height) == "number"
        and value.row >= 0
        and value.row % 1 == 0
        and value.col % 1 == 0
        and value.height % 1 == 0
        and value.row < vim.o.lines
        and value.height >= 1
      then
        anchor = value
      end
    end
    if anchor then
      input_top, input_bottom, anchor_col = anchor.row, anchor.row + anchor.height - 1, anchor.col
    else
      local rows = math.max(1, vim.o.cmdheight, math.ceil((1 + vim.fn.strdisplaywidth(ctx.line)) / vim.o.columns))
      input_top, input_bottom = math.max(0, vim.o.lines - rows), vim.o.lines - 1
      anchor_col = (1 + vim.fn.strdisplaywidth(ctx.before:sub(1, ctx.start_col))) % vim.o.columns
    end
    screen = {
      row = input_top + 1,
      col = anchor_col + 1,
    }
    cursor = screen
  else
    screen = vim.fn.screenpos(ctx.winid, ctx.row + 1, ctx.start_col + 1)
    cursor = ctx.start_col == ctx.col and screen or vim.fn.screenpos(ctx.winid, ctx.row + 1, ctx.col + 1)
    if cursor.row == 0 then
      return
    end
  end
  input_top, input_bottom = input_top or cursor.row - 1, input_bottom or cursor.row - 1
  -- Rows from screenpos are one-based; floating window rows are zero-based.
  -- Anchor vertically to the cursor, since the keyword can wrap onto earlier rows.
  local below = vim.o.lines - math.max(vim.o.cmdheight, 1) - input_bottom - 3
  local above = input_top - 2
  -- Choose a side for the tallest menu before any asynchronous results arrive.
  -- Prefer below when it fits; otherwise use the side with more room.
  local upwards = below < opts.max_height and above > below
  local height = math.min(count, opts.max_height, upwards and above or below)
  if height < 1 then
    return
  end
  if menu_status then
    width = math.max(width, vim.fn.strdisplaywidth(status_text()) + 2)
  end
  width = math.min(width, opts.max_width, vim.o.columns - 4)
  -- Both the contents and the bottom border must end before the input row.
  local row = upwards and input_top - height - 2 or input_bottom + 1
  local start_col = screen.col > 0 and screen.col or cursor.col
  local col = math.max(0, math.min(start_col - 1, vim.o.columns - width - 2))
  local window_config = {
    relative = "editor",
    row = math.max(0, row),
    col = col,
    width = width,
    height = height,
    style = "minimal",
    border = opts.border,
    focusable = false,
    zindex = 100,
  }
  if (menu_status or menu_source_group) and (opts.border == "none" or opts.border == "shadow") then
    window_config.border = { "", "", "", "", "", "─", "", "" }
  end
  local next_geometry = {
    row = math.max(0, row),
    col = col,
    width = width,
    height = height,
    upwards = upwards,
    inverse = opts.inverse == true or (opts.inverse == "auto" and upwards),
    input_row = cursor.row - 1,
    input_top = input_top,
    input_bottom = input_bottom,
    filetype = ctx.filetype,
  }
  return window_config, next_geometry
end

local function paint(items, selected, ctx, config, layout, window_config, next_geometry)
  local opts = config.menu
  local height = window_config.height
  local target = selected or 1

  if target < viewport then
    viewport = target
  end
  if target >= viewport + height then
    viewport = target - height + 1
  end
  viewport = math.max(1, math.min(viewport, #items - height + 1))

  local lines, spans = {}, {}
  for row = 1, height do
    local i = viewport + (next_geometry.inverse and height - row or row - 1)
    local line, marks = "", {}
    if items[i] then
      line, marks = render.row(layout, i, items[i], ctx, opts)
    end
    lines[#lines + 1], spans[#spans + 1] = line, marks
  end

  local old_buf = buf
  buf = scratch(buf, "completion-tools-menu")

  local replace = buf ~= old_buf or not frame_lines or #frame_lines ~= #lines
  if replace then
    vim.api.nvim_buf_set_lines(buf, 0, -1, false, lines)
    vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  end

  for i, marks in ipairs(spans) do
    local changed = replace or frame_lines[i] ~= lines[i]
    if changed and not replace then
      vim.api.nvim_buf_set_lines(buf, i - 1, i, false, { lines[i] })
    end
    if changed or not vim.deep_equal(frame_spans[i], marks) then
      if not replace then
        vim.api.nvim_buf_clear_namespace(buf, ns, i - 1, i)
      end
      for _, span in ipairs(marks) do
        vim.api.nvim_buf_set_extmark(buf, ns, i - 1, span[1], {
          end_col = span[2],
          hl_group = span[3],
          priority = span[4],
        })
      end
    end
  end
  if valid(menu) then
    if not vim.deep_equal(frame_config, window_config) then
      menu:update(window_config)
    end
  else
    frame_footer = nil
    menu = float.open({
      buf = buf,
      config = window_config,
      win_options = {
        winhighlight = "Normal:CompletionToolsMenu,FloatBorder:CompletionToolsBorder,CursorLine:CompletionToolsSelected"
          .. ",Search:None,IncSearch:None,CurSearch:None",
        wrap = false,
        scrolloff = 0,
      },
    })
  end
  local win = menu.win
  vim.wo[win].cursorline = selected ~= nil
  local selected_row = target - viewport + 1
  if next_geometry.inverse then
    selected_row = height - selected_row + 1
  end
  vim.api.nvim_win_set_cursor(win, { math.max(1, selected_row), 0 })
  local moved = not vim.deep_equal(geometry, next_geometry)
  geometry = next_geometry
  frame_items, frame_selected = items, selected
  frame_layout, frame_lines, frame_spans, frame_config = layout, lines, spans, window_config
  sync_footer(window_config.width)
  sync_status_animation()
  if moved and valid(doc) and doc_item then
    M.documentation(doc_item, config, doc_content)
  end
  if ctx.mode == "cmdline" then
    -- Native command-line input can defer float painting until another key.
    vim.cmd.redraw()
  end
end

local function draw(items, selected, ctx, config, settled)
  cancel_shrink()
  if #items == 0 or vim.o.columns < 8 or vim.o.lines < 6 then
    M.hide()
    return
  end

  local opts = config.menu
  local layout = render.prepare(items, opts, vim.o.columns - 4, frame_layout)
  local window_config, next_geometry = placement(#items, layout.width, ctx, config)
  if not window_config then
    M.hide()
    return
  end

  if
    not settled
    and valid(menu)
    and geometry
    and window_config.height < geometry.height
    and opts.shrink_delay_ms > 0
  then
    -- Replace candidate text immediately, retaining only the old window height.
    window_config, next_geometry = placement(math.max(#items, geometry.height), layout.width, ctx, config)
    if window_config.height > #items then
      local token = {}
      shrink_token = token
      shrink_timer = vim.defer_fn(function()
        if shrink_token ~= token then
          return
        end

        shrink_timer, shrink_token = nil, nil
        local context = require("completion_tools.context")
        if valid(menu) and context.same(ctx, context.get(config)) then
          draw(items, selected, ctx, config, true)
        end
      end, opts.shrink_delay_ms)
    end
  end
  paint(items, selected, ctx, config, layout, window_config, next_geometry)
end

function M.refresh_icons(items, selected, ctx, config)
  frame_layout = nil
  M.render(items, selected, ctx, config)
end

function M.render(items, selected, ctx, config)
  draw(items, selected, ctx, config, false)
end

-- Keep an old frame clear of the live input while its replacement is pending.
-- Repaint the retained items only when the visible rows or their order change.
function M.reposition(ctx, config)
  -- New input invalidates a shrink even before its providers return a result.
  cancel_shrink()
  if not valid(menu) or not geometry then
    return false
  end
  local wc, next_geometry = placement(vim.api.nvim_buf_line_count(buf), geometry.width, ctx, config)
  if not wc then
    M.hide()
    return false
  end
  if next_geometry.inverse ~= geometry.inverse or next_geometry.height ~= geometry.height then
    local layout = render.prepare(frame_items, config.menu, vim.o.columns - 4, frame_layout)
    paint(frame_items, frame_selected, ctx, config, layout, wc, next_geometry)
    return true
  end
  if not vim.deep_equal(frame_config, wc) then
    menu:update(wc)
    frame_config = wc
    geometry = next_geometry
    if valid(doc) and doc_item then
      M.documentation(doc_item, config, doc_content)
    end
  end
  sync_footer(wc.width)
  return true
end

local function visit_markdown_nodes(bufnr, node_type, visit)
  local ok, parser = pcall(vim.treesitter.get_parser, bufnr, "markdown")
  if not ok or not parser then
    return
  end

  local query = vim.treesitter.query.parse("markdown", "(" .. node_type .. ") @node")
  for _, tree in ipairs(parser:parse()) do
    for _, node in query:iter_captures(tree:root(), bufnr) do
      visit(node)
    end
  end
end

local function conceal_markdown_fences(bufnr)
  if has_markdown then
    base_markdown.conceal_fences(bufnr, doc_ns)
    return
  end

  -- Keep fence text available for language injections even with older highlight queries.
  visit_markdown_nodes(bufnr, "fenced_code_block_delimiter", function(node)
    vim.api.nvim_buf_set_extmark(bufnr, doc_ns, node:start(), 0, { conceal_lines = "" })
  end)
end

local function conceal_rule_spacing(bufnr, markdown, lines)
  vim.api.nvim_buf_clear_namespace(bufnr, doc_rule_spacing_ns, 0, -1)
  if not markdown then
    return
  end

  -- Keep the source spacing so a rule after a paragraph still parses as a rule.
  local hidden = {}
  visit_markdown_nodes(bufnr, "thematic_break", function(node)
    local rule = node:start() + 1
    for _, step in ipairs({ -1, 1 }) do
      local row = rule + step
      while lines[row] and lines[row]:match("^%s*$") do
        if not hidden[row] then
          vim.api.nvim_buf_set_extmark(bufnr, doc_rule_spacing_ns, row - 1, 0, { conceal_lines = "" })
          hidden[row] = true
        end
        row = row + step
      end
    end
  end)
end

local function render_markdown_rules(bufnr, win, markdown, replace)
  local width = markdown and vim.api.nvim_win_get_width(win) or nil
  if not replace and width == doc_rules_width then
    return
  end
  if doc_rules_width then
    vim.api.nvim_buf_clear_namespace(bufnr, doc_rules_ns, 0, -1)
  end
  doc_rules_width = width
  if not width then
    return
  end

  visit_markdown_nodes(bufnr, "thematic_break", function(node)
    local row, col = node:start()
    local cells = width - vim.fn.virtcol({ row + 1, col + 1 }, false, win) + 1
    if cells > 0 then
      vim.api.nvim_buf_set_extmark(bufnr, doc_rules_ns, row, col, {
        virt_text = { { string.rep("─", cells), "CompletionToolsDocBorder" } },
        virt_text_pos = "overlay",
      })
    end
  end)
end

function M.documentation(item, config, document)
  if not M.visible() or not geometry then
    return false
  end
  local right, left = vim.o.columns - geometry.col - geometry.width - 4, geometry.col - 2
  local available = math.max(right, left)
  local top, bottom = 0, vim.o.lines - math.max(vim.o.cmdheight, 1) - 1
  if geometry.upwards then
    bottom = math.min(bottom, geometry.input_top - 1)
  else
    top = geometry.input_bottom + 1
  end
  -- A tall document must remain on the same side of the input as the menu.
  local opts = config.documentation
  local max_height = math.min(opts.max_height, bottom - top - 1)
  if available < 12 or max_height < 1 then
    M.hide_documentation()
    return false
  end

  local lines, language, markdown = require("completion_tools.documentation").build(item, geometry.filetype, document)
  if #lines == 0 then
    M.hide_documentation()
    return false
  end
  local preview = not document and item._path_preview or nil
  local media = preview ~= nil and preview.kind == "media"
  local width = opts.max_width
  if not media then
    width = 12
    for _, line in ipairs(lines) do
      width = math.max(width, vim.fn.strdisplaywidth(line))
    end
  end
  width = math.min(width, opts.max_width, available)
  local col = right >= width and geometry.col + geometry.width + 2 or geometry.col - width - 2
  local reuse_media = media and doc_token and doc_item == item and valid(doc)
  local replace = not reuse_media
    and (media or doc_token or not valid(doc) or language ~= doc_language or not vim.deep_equal(lines, doc_lines))
  doc_buf = scratch(doc_buf, "completion-tools-documentation")
  if replace then
    close_doc_view()
    if not doc_border_labels then
      vim.treesitter.stop(doc_buf)
    end
    vim.api.nvim_buf_clear_namespace(doc_buf, doc_ns, 0, -1)
    vim.bo[doc_buf].syntax = ""
  end

  local height = media and max_height or 1
  local wc = {
    relative = "editor",
    row = math.max(top, math.min(geometry.row, bottom - height - 1)),
    col = col,
    width = width,
    height = height,
    style = "minimal",
    border = opts.border,
    focusable = false,
    zindex = 101,
  }
  local keep_scroll = not media and not doc_media and item == doc_item and valid(doc)
  if valid(doc) then
    if vim.api.nvim_win_get_width(doc.win) ~= width then
      vim.api.nvim_win_resize(doc.win, width, -1, {})
    end
  else
    doc = document_window.open({
      buf = doc_buf,
      config = wc,
      scrollbar = not media and document_scrollbar or nil,
      border_labels = not media and doc_border_labels or nil,
      win_options = {
        conceallevel = 0,
        concealcursor = "nvic",
        winhighlight = "Normal:CompletionToolsDoc,FloatBorder:CompletionToolsDocBorder"
          .. ",Search:None,IncSearch:None,CurSearch:None",
      },
    })
    doc_media = media
    if has_preview and not doc_border_labels then
      local owner = doc
      vim.api.nvim_create_autocmd("WinClosed", {
        pattern = tostring(owner.win),
        once = true,
        callback = function()
          if doc == owner then
            close_doc_position()
          end
        end,
      })
    end
  end
  local doc_win = doc.win
  vim.wo[doc_win].wrap = not media
  vim.wo[doc_win].smoothscroll = not media
  local shared_markdown = doc.set_format ~= nil
  local format = markdown and "markdown" or nil
  if not shared_markdown then
    vim.wo[doc_win].conceallevel = markdown and 2 or 0
  end
  if replace then
    if doc_border_labels or shared_markdown then
      doc:set_content({
        lines = lines,
        language = language or false,
        format = shared_markdown and format or nil,
        markdown = document_markdown,
        scroll = keep_scroll and "keep" or "top",
      })
    else
      if has_preview then
        doc:set_lines(lines)
      else
        vim.api.nvim_buf_set_lines(doc_buf, 0, -1, false, lines)
      end
      if language then
        pcall(vim.treesitter.start, doc_buf, vim.treesitter.language.get_lang(language) or language)
      end
    end
    if not shared_markdown and language == "markdown" then
      conceal_markdown_fences(doc_buf)
    end
    doc_lines, doc_language = lines, language
  elseif shared_markdown and doc_markdown ~= markdown then
    doc:set_format(format or false, document_markdown)
  end
  if replace or doc_markdown ~= markdown then
    conceal_rule_spacing(doc_buf, markdown, lines)
  end
  doc_markdown = markdown
  if not media then
    if doc.content_height then
      wc.height = doc:content_height({ max_height = max_height })
    else
      wc.height = math.min(max_height, math.max(1, vim.api.nvim_win_text_height(doc_win, {}).all))
    end
    wc.row = math.max(top, math.min(geometry.row, bottom - wc.height - 1))
  end
  doc:update(wc)
  if not shared_markdown then
    render_markdown_rules(doc_buf, doc_win, markdown, replace)
  end
  if replace and not doc_border_labels then
    vim.api.nvim_win_set_cursor(doc_win, { 1, 0 })
  end
  if has_preview and doc_media ~= media then
    doc:set_scrollbar(not media and document_scrollbar or false)
    if doc_border_labels then
      doc:set_border_labels(media and { bottom = false } or doc_border_labels)
    end
    doc_media = media
  end
  if opts.on_render then
    local ok, err = pcall(opts.on_render, { buf = doc_buf, win = doc_win, item = item, preview = preview })
    if not ok then
      vim.notify("completion-tools documentation.on_render: " .. tostring(err), vim.log.levels.ERROR)
    end
  end
  doc_item, doc_content = item, document
  if media then
    if not doc_border_labels then
      update_doc_position(nil)
    end
    if reuse_media then
      if doc_view then
        doc_view:resize()
      end
    else
      local token, target_buf, target_win = {}, doc_buf, doc_win
      doc_token = token
      doc_view = require("completion_tools.sources.path.preview").render(preview, target_buf, target_win, function()
        return doc_token == token
          and vim.api.nvim_win_is_valid(target_win)
          and vim.api.nvim_win_get_buf(target_win) == target_buf
      end)
    end
  elseif has_preview then
    local position = doc:refresh()
    if not doc_border_labels then
      update_doc_position(position)
    end
  end
  return true
end

function M.scroll_documentation(delta)
  if not valid(doc) or doc_view then
    return false
  end
  if has_preview then
    local scrolled, position = doc:scroll(delta)
    if not doc_border_labels and not doc_media then
      update_doc_position(position)
    end
    return scrolled
  end
  local win = doc.win
  vim.api.nvim_win_call(win, function()
    local count = math.abs(delta)
    if delta > 0 then
      local view = vim.fn.winsaveview()
      local remaining = vim.api.nvim_win_text_height(win, {
        start_row = view.topline - 1,
        start_vcol = view.skipcol,
      }).all
      count = math.min(count, remaining - vim.api.nvim_win_get_height(win))
    end
    if count > 0 then
      vim.cmd("normal! " .. count .. (delta > 0 and "\5" or "\25"))
    end
  end)
  return true
end

function M.dispose()
  M.hide()
  require("completion_tools.theme").dispose()
  require("completion_tools.highlight").clear()
  for _, id in ipairs({ buf or -1, doc_buf or -1 }) do
    if vim.api.nvim_buf_is_valid(id) then
      vim.api.nvim_buf_delete(id, { force = true })
    end
  end
  buf, doc_buf = nil, nil
end

return M
