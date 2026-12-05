using System.IO;
using System.Text;
using SyncWatch.Room;

namespace SyncWatch;

/// <summary>Read the packaged public origin without restoring or creating a session.</summary>
internal static class AccountDeployment
{
    internal static string Read(string? directory = null)
    {
        try
        {
            string path = Path.Combine(directory ?? AppContext.BaseDirectory, "AccountServiceOrigin.txt");
            if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0) return "";
            using var file = File.OpenRead(path);
            Span<byte> bytes = stackalloc byte[258];
            int length = file.ReadAtLeast(bytes, bytes.Length, false);
            if (length is < 2 or > 257 || bytes[length - 1] != 10) return "";
            bytes = bytes[..(length - 1)];
            foreach (byte value in bytes)
                if (value is < 33 or > 126) return "";
            string origin = Encoding.ASCII.GetString(bytes);
            if (!origin.StartsWith("https://", StringComparison.Ordinal)) return "";
            _ = new RoomAddress(origin);
            return origin;
        }
        catch (IOException) { return ""; }
        catch (UnauthorizedAccessException) { return ""; }
    }
}
