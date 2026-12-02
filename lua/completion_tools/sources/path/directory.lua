local M = {}

-- Visit entries in asynchronous batches. Returning true from visit stops the scan.
function M.read(path, cancelled, visit, done)
  local uv = vim.uv
  uv.fs_opendir(path, function(open_err, dir)
    vim.schedule(function()
      if not dir then
        if not cancelled() then
          done(open_err, false)
        end
        return
      end

      local function finish(err)
        uv.fs_closedir(dir, function() end)
        if not cancelled() then
          done(err, true)
        end
      end

      local function read()
        if cancelled() then
          finish()
          return
        end
        uv.fs_readdir(dir, function(err, entries)
          vim.schedule(function()
            if cancelled() or err or not entries then
              finish(err)
              return
            end
            for _, entry in ipairs(entries) do
              if visit(entry) then
                finish()
                return
              end
            end
            read()
          end)
        end)
      end

      read()
    end)
  end, 128)
end

return M
