package syncwatch

import java.io.IOException
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.Path
import syncwatch.room.RoomAddress

/** Read the packaged public endpoint. Do not select or restore an account. */
internal object AccountDeployment {
    fun bundledOrigin(): String {
        val directory = runCatching {
            Path.of(AccountDeployment::class.java.protectionDomain.codeSource.location.toURI()).parent
        }.getOrNull()
        return directory?.let(::read).orEmpty()
    }

    fun read(directory: Path): String {
        val path = directory.resolve("AccountServiceOrigin.txt")
        return try {
            if (!Files.isRegularFile(path, NOFOLLOW_LINKS)) return ""
            val bytes = Files.newInputStream(path, NOFOLLOW_LINKS).use { it.readNBytes(258) }
            if (bytes.size !in 2..257 || bytes.last() != 10.toByte()) return ""
            if ((0 until bytes.lastIndex).any { bytes[it].toInt() !in 33..126 }) return ""
            val value = String(bytes, 0, bytes.size - 1, Charsets.US_ASCII)
            if (!value.startsWith("https://")) return ""
            RoomAddress(value)
            value
        } catch (_: IOException) {
            ""
        } catch (_: SecurityException) {
            ""
        }
    }
}
