local M = {}
local file = require("base_tools.file")
local directory = require("completion_tools.sources.path.directory")
local media = {
  png = true,
  jpg = true,
  jpeg = true,
  gif = true,
  webp = true,
  avif = true,
  heic = true,
  bmp = true,
  tif = true,
  tiff = true,
  svg = true,
  pdf = true,
}

function M.new(path_opts)
  local opts =
    vim.tbl_extend("force", { enabled = true, max_bytes = 64 * 1024, max_lines = 100 }, path_opts.preview or {})
  local pending, closed = {}, false

  local function read_directory(path, cancelled, finish)
    local lines, scanned, truncated = {}, 0, false
    directory.read(path, cancelled, function(entry)
      scanned = scanned + 1
      if scanned > path_opts.max_entries then
        truncated = true
        return true
      end
      if path_opts.show_hidden or entry.name:sub(1, 1) ~= "." then
        if #lines >= opts.max_lines then
          truncated = true
          return true
        end
        lines[#lines + 1] = vim.fn.strtrans(entry.name) .. (entry.type == "directory" and "/" or "")
      end
    end, function(err)
      if err then
        finish("Cannot preview: " .. tostring(err))
        return
      end
      table.sort(lines)
      if #lines == 0 and not truncated then
        lines[1] = "No visible entries"
      end
      finish(nil, { kind = "directory", path = path, lines = lines, truncated = truncated })
    end)
  end

  local function resolve(entry, callback)
    local item = vim.deepcopy(entry.item)
    local data = item.data
    if not data or not data.path then
      callback(item)
      return
    end
    item.detail = data.path
    if not opts.enabled then
      callback(item)
      return
    end
    local extension = data.path:match("%.([^./]+)$")
    if not data.directory and extension and media[extension:lower()] then
      item._path_preview = { kind = "media", path = data.path }
      callback(item)
      return
    end
    local token = {}
    local function cancelled()
      return closed or not pending[token]
    end
    local function cancel()
      pending[token] = nil
      if token.cancel_read then
        token.cancel_read()
      end
    end
    pending[token] = cancel
    local function finish(message, preview)
      vim.schedule(function()
        if cancelled() then
          return
        end
        pending[token] = nil
        item.documentation = message and { kind = "plaintext", value = message } or nil
        item._path_preview = preview
        callback(item)
      end)
    end
    if data.directory then
      read_directory(data.path, cancelled, finish)
      return cancel
    end

    token.cancel_read = file.read_prefix(data.path, opts.max_bytes, function(err, text, truncated)
      if not text then
        finish("Cannot preview: " .. tostring(err))
      elseif text:find("\0", 1, true) then
        finish("Binary file — no text preview")
      else
        local lines = vim.split(text, "\n", { plain = true })
        if lines[#lines] == "" and #lines > 1 then
          table.remove(lines)
        end
        truncated = truncated or #lines > opts.max_lines
        local preview = {}
        for index = 1, math.min(#lines, opts.max_lines) do
          local line = lines[index]:gsub("\r$", "")
          truncated = truncated or #line > 2000
          local ending = math.min(#line, 2000)
          while ending > 0 and (line:byte(ending + 1) or 0) >= 128 and line:byte(ending + 1) < 192 do
            ending = ending - 1
          end
          local clipped = line:sub(1, ending):gsub("[\1-\8\11-\31\127]", " ")
          -- A byte-limited read may end in the middle of a UTF-8 character.
          clipped = clipped:gsub("[\194-\244][\128-\191]*$", function(char)
            local first = char:byte()
            local bytes = first < 224 and 2 or first < 240 and 3 or 4
            return #char < bytes and "" or char
          end)
          preview[index] = clipped
        end
        finish(nil, {
          kind = "text",
          path = data.path,
          lines = preview,
          truncated = truncated,
          filetype = vim.filetype.match({ filename = data.path }) or "",
        })
      end
    end)
    return cancel
  end
  return {
    resolve = resolve,
    dispose = function()
      closed = true
      for _, cancel in pairs(pending) do
        cancel()
      end
    end,
  }
end

-- Borrow the documentation pane; image-tools owns conversions and terminal leases.
function M.render(preview, buf, win, current)
  local function fail(message)
    if current() then
      vim.api.nvim_buf_set_lines(buf, 0, -1, false, {
        preview.path,
        "",
        "Preview: " .. tostring(message):gsub("[\r\n]", " "),
      })
    end
  end

  local loaded, image = pcall(require, "image_tools")
  if not loaded or type(image.render) ~= "function" then
    fail("Image/PDF preview requires image-tools.nvim with the embedded render API")
    return
  end
  local ok, view, err = pcall(image.render, {
    path = preview.path,
    buf = buf,
    win = win,
    page = 1,
    fit_pixels = true,
    is_valid = current,
    on_error = fail,
  })
  if not ok or not view then
    fail(ok and err or view)
    return
  end
  return view
end

return M
